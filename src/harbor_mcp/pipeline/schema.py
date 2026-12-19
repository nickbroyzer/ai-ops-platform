"""The schema every cleaned row must satisfy before it can be loaded (same shape the MCP server reads)."""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


def _iso_date(value: str) -> str:
    date.fromisoformat(value)
    return value


class _Record(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class OrderLine(_Record):
    sku: str = Field(pattern=r"^HS-[A-Z0-9]+-[A-Z0-9]+$")
    qty: int = Field(ge=1, le=100_000)


class OrderRecord(_Record):
    order_id: str = Field(pattern=r"^SO-\d{5}$")
    customer_id: str = Field(pattern=r"^C-\d{4}$")
    order_date: str
    status: Literal["processing", "shipped", "delivered", "backordered", "cancelled"]
    lines: list[OrderLine] = Field(min_length=1, max_length=100)

    _date = field_validator("order_date")(_iso_date)


class InvoiceRecord(_Record):
    invoice_id: str = Field(pattern=r"^INV-\d{4}$")
    order_id: str = Field(pattern=r"^SO-\d{5}$")
    customer_id: str = Field(pattern=r"^C-\d{4}$")
    amount: float = Field(gt=0, lt=10_000_000)
    due_date: str
    status: Literal["paid", "open", "overdue"]

    _date = field_validator("due_date")(_iso_date)


class TicketRecord(_Record):
    ticket_id: str = Field(pattern=r"^T-\d{4}$")
    customer_id: str = Field(pattern=r"^C-\d{4}$")
    order_id: str | None = Field(pattern=r"^SO-\d{5}$")
    subject: str = Field(min_length=1, max_length=200)
    status: Literal["open", "closed"]
    priority: Literal["low", "normal", "high"]
    opened: str

    _date = field_validator("opened")(_iso_date)


MODELS = {"ORDER": OrderRecord, "INVOICE": InvoiceRecord, "TICKET": TicketRecord}

