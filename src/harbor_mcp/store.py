"""In-memory store over Harbor Supply's FICTIONAL sample data.

Step 1 keeps the data in memory, loaded from data/sample/harbor_supply.json.
Later steps swap this for the pipeline's output and DynamoDB behind the same methods.
"""

from __future__ import annotations

import copy
import hashlib
import json
import threading
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

DEFAULT_DATA_PATH = Path(__file__).resolve().parents[2] / "data" / "sample" / "harbor_supply.json"

ORDER_STATUSES = {"processing", "shipped", "delivered", "backordered", "cancelled"}
TICKET_STATUSES = {"open", "closed"}
TICKET_PRIORITIES = {"low", "normal", "high"}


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


class HarborStore:
    def __init__(self, data: dict[str, Any], today: date | None = None) -> None:
        self._lock = threading.Lock()
        self._today = today
        self.notice: str = data.get("_notice", "")
        self.customers = {c["customer_id"]: c for c in data["customers"]}
        self.products = {p["sku"]: p for p in data["products"]}
        self.orders = {o["order_id"]: o for o in data["orders"]}
        self.invoices = list(data["invoices"])
        self.tickets = {t["ticket_id"]: t for t in data["tickets"]}
        # idempotency key -> (request fingerprint, ticket_id)
        self._idempotency: dict[str, tuple[str, str]] = {}

    @classmethod
    def from_file(cls, path: Path | str = DEFAULT_DATA_PATH) -> HarborStore:
        with open(path, encoding="utf-8") as fh:
            return cls(json.load(fh))

    # ---- reads -------------------------------------------------------------

    def _customer(self, customer_id: str) -> dict[str, Any]:
        try:
            return self.customers[customer_id]
        except KeyError:
            raise NotFound(f"No customer {customer_id!r}") from None

    def _order_total(self, order: dict[str, Any]) -> float:
        return round(sum(self.products[line["sku"]]["unit_price"] * line["qty"] for line in order["lines"]), 2)

    def get_order(self, order_id: str) -> dict[str, Any]:
        order = self.orders.get(order_id)
        if order is None:
            raise NotFound(f"No order {order_id!r}")
        customer = self.customers[order["customer_id"]]
        lines = []
        for line in order["lines"]:
            product = self.products[line["sku"]]
            lines.append(
                {
                    "sku": line["sku"],
                    "name": product["name"],
                    "qty": line["qty"],
                    "unit_price": product["unit_price"],
                    "line_total": round(product["unit_price"] * line["qty"], 2),
                }
            )
        invoice = next((i for i in self.invoices if i["order_id"] == order_id), None)
        return {
            "order_id": order_id,
            "customer_id": customer["customer_id"],
            "customer_name": customer["name"],
            "order_date": order["order_date"],
            "status": order["status"],
            "lines": lines,
            "total": self._order_total(order),
            "invoice": copy.deepcopy(invoice),
        }

    def list_orders(self, customer_id: str | None = None, status: str | None = None) -> list[dict[str, Any]]:
        if customer_id is not None:
            self._customer(customer_id)
        if status is not None and status not in ORDER_STATUSES:
            raise InvalidInput(f"status must be one of {sorted(ORDER_STATUSES)}")
        result = []
        for order in sorted(self.orders.values(), key=lambda o: o["order_id"]):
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
                    "total": self._order_total(order),
                }
            )
        return result

    def check_inventory(self, sku: str) -> dict[str, Any]:
        product = self.products.get(sku)
        if product is None:
            raise NotFound(f"No product {sku!r}")
        backordered = sum(
            line["qty"]
            for order in self.orders.values()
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

    def list_tickets(self, customer_id: str | None = None, status: str | None = "open") -> list[dict[str, Any]]:
        if customer_id is not None:
            self._customer(customer_id)
        if status is not None and status not in TICKET_STATUSES:
            raise InvalidInput(f"status must be one of {sorted(TICKET_STATUSES)}")
        return [
            copy.deepcopy(t)
            for t in sorted(self.tickets.values(), key=lambda t: t["ticket_id"])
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
        self._customer(customer_id)
        if order_id is not None:
            order = self.orders.get(order_id)
            if order is None:
                raise NotFound(f"No order {order_id!r}")
            if order["customer_id"] != customer_id:
                raise InvalidInput(f"Order {order_id} does not belong to customer {customer_id}")

        fingerprint = hashlib.sha256(
            json.dumps([customer_id, subject, priority, order_id], separators=(",", ":")).encode()
        ).hexdigest()

        with self._lock:
            seen = self._idempotency.get(key)
            if seen is not None:
                seen_fingerprint, ticket_id = seen
                if seen_fingerprint != fingerprint:
                    raise IdempotencyConflict("idempotency_key was already used for a different ticket request")
                return TicketResult(copy.deepcopy(self.tickets[ticket_id]), created=False)

            next_number = max(int(t.removeprefix("T-")) for t in self.tickets) + 1
            ticket = {
                "ticket_id": f"T-{next_number}",
                "customer_id": customer_id,
                "order_id": order_id,
                "subject": subject,
                "status": "open",
                "priority": priority,
                "opened": (self._today or date.today()).isoformat(),
            }
            self.tickets[ticket["ticket_id"]] = ticket
            self._idempotency[key] = (fingerprint, ticket["ticket_id"])
            return TicketResult(copy.deepcopy(ticket), created=True)
