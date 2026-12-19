"""Harbor Supply data access over FICTIONAL sample data.

`HarborStore` holds the business rules. It reads and writes through a backend:
- `MemoryBackend`: the sample JSON in memory (local runs and most tests)
- `DynamoBackend` (harbor_mcp.dynamo): one DynamoDB table (AWS)
"""

from __future__ import annotations

import copy
import hashlib
import json
import threading
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Protocol

DEFAULT_DATA_PATH = Path(__file__).resolve().parent / "data" / "harbor_supply.json"

ORDER_STATUSES = {"processing", "shipped", "delivered", "backordered", "cancelled"}
TICKET_STATUSES = {"open", "closed"}
INVOICE_STATUSES = {"open", "paid", "overdue"}
TICKET_PRIORITIES = {"low", "normal", "high"}

# Entity kinds and the field that is each record's id.
KINDS = {
    "CUSTOMER": "customer_id",
    "PRODUCT": "sku",
    "ORDER": "order_id",
    "INVOICE": "invoice_id",
    "TICKET": "ticket_id",
}
SAMPLE_KEYS = {"CUSTOMER": "customers", "PRODUCT": "products", "ORDER": "orders", "INVOICE": "invoices", "TICKET": "tickets"}


class NotFound(LookupError):
    """A record the caller asked for does not exist."""


class InvalidInput(ValueError):
    """The caller sent a value the store will not accept."""


class IdempotencyConflict(ValueError):
    """An idempotency key was reused with a different request."""


@dataclass(frozen=True)
class TicketResult:
    ticket: dict[str, Any]
    created: bool


class Backend(Protocol):
    def items(self, kind: str) -> dict[str, dict[str, Any]]:
        """All records of one kind, keyed by id."""

    def get(self, kind: str, item_id: str) -> dict[str, Any] | None:
        """One record, or None."""

    def put_new(self, kind: str, item_id: str, rec: dict[str, Any]) -> bool:
        """Insert a record only if that id does not exist yet. True if inserted, False if it was already there.

        The data pipeline's load step uses this, so loading the same rows twice cannot overwrite or duplicate anything.
        """

    def raise_ticket_counter(self, highest: int) -> None:
        """Make sure the next ticket created by the server gets a number above `highest`."""

    def create_ticket_once(self, key: str, fingerprint: str, fields: dict[str, Any]) -> TicketResult:
        """Create a ticket for this idempotency key exactly once.

        Same key + same fingerprint returns the first ticket with created=False.
        Same key + different fingerprint raises IdempotencyConflict.
        """


def load_sample(path: Path | str = DEFAULT_DATA_PATH) -> dict[str, Any]:
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


class MemoryBackend:
    def __init__(self, data: dict[str, Any]) -> None:
        self._lock = threading.Lock()
        self._items = {
            kind: {rec[id_field]: copy.deepcopy(rec) for rec in data[SAMPLE_KEYS[kind]]}
            for kind, id_field in KINDS.items()
        }
        self._idempotency: dict[str, tuple[str, str]] = {}

    def items(self, kind: str) -> dict[str, dict[str, Any]]:
        return copy.deepcopy(self._items[kind])

    def get(self, kind: str, item_id: str) -> dict[str, Any] | None:
        rec = self._items[kind].get(item_id)
        return copy.deepcopy(rec)

    def put_new(self, kind: str, item_id: str, rec: dict[str, Any]) -> bool:
        with self._lock:
            if item_id in self._items[kind]:
                return False
            self._items[kind][item_id] = copy.deepcopy(rec)
            return True

    def raise_ticket_counter(self, highest: int) -> None:
        """Nothing to do: the next number is computed from the highest ticket id present."""

    def create_ticket_once(self, key: str, fingerprint: str, fields: dict[str, Any]) -> TicketResult:
        with self._lock:
            seen = self._idempotency.get(key)
            if seen is not None:
                seen_fingerprint, ticket_id = seen
                if seen_fingerprint != fingerprint:
                    raise IdempotencyConflict("idempotency_key was already used for a different ticket request")
                return TicketResult(copy.deepcopy(self._items["TICKET"][ticket_id]), created=False)
            tickets = self._items["TICKET"]
            number = max((int(t.removeprefix("T-")) for t in tickets), default=9000) + 1
            ticket = {"ticket_id": f"T-{number}", **fields}
            tickets[ticket["ticket_id"]] = ticket
            self._idempotency[key] = (fingerprint, ticket["ticket_id"])
            return TicketResult(copy.deepcopy(ticket), created=True)


class HarborStore:
    def __init__(self, backend: Backend, today: date | None = None) -> None:
        self.backend = backend
        self._today = today

    @classmethod
    def in_memory(cls, data: dict[str, Any] | None = None, today: date | None = None) -> HarborStore:
        return cls(MemoryBackend(data if data is not None else load_sample()), today=today)

    @classmethod
    def from_file(cls, path: Path | str = DEFAULT_DATA_PATH) -> HarborStore:
        return cls.in_memory(load_sample(path))

    # ---- reads -------------------------------------------------------------

    def _require_customer(self, customer_id: str) -> dict[str, Any]:
        customer = self.backend.get("CUSTOMER", customer_id)
        if customer is None:
            raise NotFound(f"No customer {customer_id!r}")
        return customer

    @staticmethod
    def _order_total(order: dict[str, Any], products: dict[str, dict[str, Any]]) -> float:
        return round(sum(products[line["sku"]]["unit_price"] * line["qty"] for line in order["lines"]), 2)

    def get_order(self, order_id: str) -> dict[str, Any]:
        order = self.backend.get("ORDER", order_id)
        if order is None:
            raise NotFound(f"No order {order_id!r}")
        customer = self._require_customer(order["customer_id"])
        products = self.backend.items("PRODUCT")
        lines = []
        for line in order["lines"]:
            product = products[line["sku"]]
            lines.append(
                {
                    "sku": line["sku"],
                    "name": product["name"],
                    "qty": line["qty"],
                    "unit_price": product["unit_price"],
                    "line_total": round(product["unit_price"] * line["qty"], 2),
                }
            )
        invoice = next((i for i in self.backend.items("INVOICE").values() if i["order_id"] == order_id), None)
        return {
            "order_id": order_id,
            "customer_id": customer["customer_id"],
            "customer_name": customer["name"],
            "order_date": order["order_date"],
            "status": order["status"],
            "lines": lines,
            "total": self._order_total(order, products),
            "invoice": invoice,
        }

    def list_orders(self, customer_id: str | None = None, status: str | None = None) -> list[dict[str, Any]]:
        if customer_id is not None:
            self._require_customer(customer_id)
        if status is not None and status not in ORDER_STATUSES:
            raise InvalidInput(f"status must be one of {sorted(ORDER_STATUSES)}")
        products = self.backend.items("PRODUCT")
        result = []
        for order in sorted(self.backend.items("ORDER").values(), key=lambda o: o["order_id"]):
            if customer_id is not None and order["customer_id"] != customer_id:
                continue
            if status is not None and order["status"] != status:
                continue
            result.append(
                {
                    "order_id": order["order_id"],
                    "customer_id": order["customer_id"],
                    "order_date": order["order_date"],
                    "status": order["status"],
                    "total": self._order_total(order, products),
                }
            )
        return result

    def check_inventory(self, sku: str) -> dict[str, Any]:
        product = self.backend.get("PRODUCT", sku)
        if product is None:
            raise NotFound(f"No product {sku!r}")
        backordered = sum(
            line["qty"]
            for order in self.backend.items("ORDER").values()
            if order["status"] == "backordered"
            for line in order["lines"]
            if line["sku"] == sku
        )
        return {
            "sku": sku,
            "name": product["name"],
            "warehouse": product["warehouse"],
            "on_hand": product["on_hand"],
            "reorder_point": product["reorder_point"],
            "below_reorder_point": product["on_hand"] < product["reorder_point"],
            "backordered_qty": backordered,
            "unit_price": product["unit_price"],
        }

    def list_inventory(self, below_reorder_only: bool = False) -> list[dict[str, Any]]:
        """Every SKU with stock and reorder point; `below_reorder_only` keeps only the low-stock ones."""
        rows = []
        for product in sorted(self.backend.items("PRODUCT").values(), key=lambda p: p["sku"]):
            below = product["on_hand"] < product["reorder_point"]
            if below_reorder_only and not below:
                continue
            rows.append(
                {
                    "sku": product["sku"],
                    "name": product["name"],
                    "warehouse": product["warehouse"],
                    "on_hand": product["on_hand"],
                    "reorder_point": product["reorder_point"],
                    "below_reorder_point": below,
                }
            )
        return rows

    def list_invoices(self, status: str | None = None, customer_id: str | None = None) -> list[dict[str, Any]]:
        if customer_id is not None:
            self._require_customer(customer_id)
        if status is not None and status not in INVOICE_STATUSES:
            raise InvalidInput(f"status must be one of {sorted(INVOICE_STATUSES)}")
        return [
            i
            for i in sorted(self.backend.items("INVOICE").values(), key=lambda i: i["invoice_id"])
            if (customer_id is None or i["customer_id"] == customer_id) and (status is None or i["status"] == status)
        ]

    def list_tickets(self, customer_id: str | None = None, status: str | None = "open") -> list[dict[str, Any]]:
        if customer_id is not None:
            self._require_customer(customer_id)
        if status is not None and status not in TICKET_STATUSES:
            raise InvalidInput(f"status must be one of {sorted(TICKET_STATUSES)}")
        return [
            t
            for t in sorted(self.backend.items("TICKET").values(), key=lambda t: t["ticket_id"])
            if (customer_id is None or t["customer_id"] == customer_id) and (status is None or t["status"] == status)
        ]

    # ---- write -------------------------------------------------------------

    def create_ticket(
        self,
        *,
        idempotency_key: str,
        customer_id: str,
        subject: str,
        priority: str = "normal",
        order_id: str | None = None,
    ) -> TicketResult:
        key = idempotency_key.strip()
        if not 8 <= len(key) <= 128:
            raise InvalidInput("idempotency_key must be 8 to 128 characters")
        subject = subject.strip()
        if not 1 <= len(subject) <= 200:
            raise InvalidInput("subject must be 1 to 200 characters")
        if priority not in TICKET_PRIORITIES:
            raise InvalidInput(f"priority must be one of {sorted(TICKET_PRIORITIES)}")
        self._require_customer(customer_id)
        if order_id is not None:
            order = self.backend.get("ORDER", order_id)
            if order is None:
                raise NotFound(f"No order {order_id!r}")
            if order["customer_id"] != customer_id:
                raise InvalidInput(f"Order {order_id} does not belong to customer {customer_id}")

        fingerprint = hashlib.sha256(
            json.dumps([customer_id, subject, priority, order_id], separators=(",", ":")).encode()
        ).hexdigest()
        fields = {
            "customer_id": customer_id,
            "order_id": order_id,
            "subject": subject,
            "status": "open",
            "priority": priority,
            "opened": (self._today or date.today()).isoformat(),
        }
        return self.backend.create_ticket_once(key, fingerprint, fields)
