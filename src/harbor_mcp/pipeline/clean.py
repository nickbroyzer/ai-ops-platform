"""Cleaning rules. Each rule is a small pure function: raw text in, normalized value out, or RowError.

A rule that changes a value records the change in `fixes` (a Counter keyed by rule name), so the run report can
say how much was repaired, not only how much was rejected.
"""

from __future__ import annotations

import re
from collections import Counter
from datetime import date, datetime

# Reject reason codes. These are the keys of "rejected by reason" in the run report.
MISSING_FIELD = "missing_field"
BAD_ID = "bad_id"
BAD_DATE = "bad_date"
BAD_STATUS = "bad_status"
BAD_PRIORITY = "bad_priority"
BAD_QUANTITY = "bad_quantity"
BAD_AMOUNT = "bad_amount"
BAD_ITEMS = "bad_items"
BAD_SUBJECT = "bad_subject"
UNKNOWN_CUSTOMER = "unknown_customer"
UNKNOWN_SKU = "unknown_sku"
UNKNOWN_ORDER = "unknown_order"
ORDER_CUSTOMER_MISMATCH = "order_customer_mismatch"
TOTAL_MISMATCH = "total_mismatch"
INVOICE_TOTAL_MISMATCH = "invoice_total_mismatch"
DUPLICATE_ROW = "duplicate_row"
CONFLICTING_DUPLICATE = "conflicting_duplicate"
CONFLICTS_WITH_LOADED = "conflicts_with_loaded_record"
SCHEMA_VIOLATION = "schema_violation"

BLANKS = {"", "n/a", "na", "null", "none", "nan", "-", "--", "?", "tbd"}
DATE_MIN = date(2020, 1, 1)
DATE_MAX = date(2030, 12, 31)


class RowError(Exception):
    """A row cannot be repaired. `code` is the stable reason; `detail` says what exactly was wrong."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail


def blank_to_none(value: object) -> str | None:
    """Trim whitespace; the usual 'nothing here' spellings (N/A, null, -, ...) become None."""
    if value is None:
        return None
    text = re.sub(r"\s+", " ", str(value)).strip()
    return None if text.lower() in BLANKS else text


def require(value: str | None, field: str) -> str:
    if value is None:
        raise RowError(MISSING_FIELD, f"{field} is empty")
    return value


# ---- identifiers ---------------------------------------------------------------------------------------------------

ID_FORMATS = {
    "order_id": ("SO", 5),
    "invoice_id": ("INV", 4),
    "ticket_id": ("T", 4),
    "customer_id": ("C", 4),
}


def clean_id(value: str, field: str, fixes: Counter[str]) -> str:
    """`so50003`, `SO 50003`, ` so_50003 `, `SO#50003` -> `SO-50003`. Anything else is a bad id."""
    prefix, digits = ID_FORMATS[field]
    match = re.fullmatch(rf"{prefix}[\s\-_#.]*(\d{{{digits}}})", value.strip().upper())
    if match is None:
        raise RowError(BAD_ID, f"{field} {value!r} does not look like {prefix}-{'0' * digits}")
    cleaned = f"{prefix}-{match.group(1)}"
    if cleaned != value:
        fixes["id_normalized"] += 1
    return cleaned


def clean_sku(value: str, fixes: Counter[str]) -> str:
    """`hs rope 12`, `HS_ROPE_12` -> `HS-ROPE-12`."""
    cleaned = re.sub(r"[\s_]+", "-", value.strip().upper())
    if re.fullmatch(r"HS-[A-Z0-9]+-[A-Z0-9]+", cleaned) is None:
        raise RowError(BAD_ID, f"sku {value!r} does not look like HS-NAME-SIZE")
    if cleaned != value:
        fixes["sku_normalized"] += 1
    return cleaned


# ---- dates ---------------------------------------------------------------------------------------------------------

# Slash dates are read month first, US style: 03/04/2026 is March 4, 2026 (2026-03-04), not 3 April. A value above 12 in
# the first slot (25/03/2026) is not a valid month, so it is rejected, not guessed. See docs/DECISIONS.md D25.
DATE_FORMATS = (
    "%Y-%m-%d",
    "%Y/%m/%d",
    "%m/%d/%Y",
    "%d-%b-%Y",
    "%d %b %Y",
    "%d %B %Y",
    "%b %d, %Y",
    "%B %d, %Y",
    "%Y%m%d",
)


def clean_date(value: str, field: str, fixes: Counter[str]) -> str:
    text = value.strip()
    for fmt in DATE_FORMATS:
        try:
            parsed = datetime.strptime(text, fmt).date()
        except ValueError:
            continue
        if not DATE_MIN <= parsed <= DATE_MAX:
            raise RowError(BAD_DATE, f"{field} {value!r} is outside {DATE_MIN} to {DATE_MAX}")
        iso = parsed.isoformat()
        if iso != text:
            fixes["date_reformatted"] += 1
        return iso
    raise RowError(BAD_DATE, f"{field} {value!r} is not a date in any known format")


# ---- numbers -------------------------------------------------------------------------------------------------------


def clean_amount(value: str, field: str, fixes: Counter[str]) -> float:
    """`$1,234.50`, `USD 1234.5`, `1234.5` -> 1234.5. Zero and negative amounts are rejected."""
    text = re.sub(r"(?i)usd|\$", "", value).replace(",", "").strip()
    if text != value.strip():
        fixes["amount_normalized"] += 1
    try:
        amount = round(float(text), 2)
    except ValueError:
        raise RowError(BAD_AMOUNT, f"{field} {value!r} is not an amount") from None
    if amount != amount or amount in (float("inf"), float("-inf")) or amount <= 0:
        raise RowError(BAD_AMOUNT, f"{field} {value!r} must be a positive amount")
    return amount


def clean_quantity(value: str, fixes: Counter[str]) -> int:
    match = re.fullmatch(r"(\d+)(\.0+)?", value.strip())
    if match is None or int(match.group(1)) < 1:
        raise RowError(BAD_QUANTITY, f"quantity {value!r} must be a whole number of 1 or more")
    if match.group(2):
        fixes["quantity_normalized"] += 1
    return int(match.group(1))


# ---- enumerations --------------------------------------------------------------------------------------------------

ORDER_STATUS_ALIASES = {
    "processing": "processing",
    "in progress": "processing",
    "pending": "processing",
    "shipped": "shipped",
    "sent": "shipped",
    "delivered": "delivered",
    "complete": "delivered",
    "completed": "delivered",
    "backordered": "backordered",
    "back ordered": "backordered",
    "back-ordered": "backordered",
    "cancelled": "cancelled",
    "canceled": "cancelled",
}
INVOICE_STATUS_ALIASES = {
    "paid": "paid",
    "open": "open",
    "unpaid": "open",
    "outstanding": "open",
    "overdue": "overdue",
    "past due": "overdue",
    "late": "overdue",
}
TICKET_STATUS_ALIASES = {"open": "open", "opened": "open", "new": "open", "closed": "closed", "resolved": "closed", "done": "closed"}
PRIORITY_ALIASES = {
    "low": "low",
    "l": "low",
    "normal": "normal",
    "medium": "normal",
    "med": "normal",
    "n": "normal",
    "high": "high",
    "h": "high",
    "urgent": "high",
    "p1": "high",
    "p2": "normal",
    "p3": "low",
}


def clean_enum(value: str, aliases: dict[str, str], field: str, code: str, fixes: Counter[str]) -> str:
    cleaned = aliases.get(value.strip().lower())
    if cleaned is None:
        raise RowError(code, f"{field} {value!r} is not one of {sorted(set(aliases.values()))}")
    if cleaned != value:
        fixes["status_normalized" if field == "status" else "priority_normalized"] += 1
    return cleaned


def clean_priority(value: str | None, fixes: Counter[str]) -> str:
    """A missing priority is not a reason to lose the ticket: it defaults to `normal`."""
    if value is None:
        fixes["priority_defaulted"] += 1
        return "normal"
    return clean_enum(value, PRIORITY_ALIASES, "priority", BAD_PRIORITY, fixes)


def clean_subject(value: str, fixes: Counter[str]) -> str:
    text = re.sub(r"[\x00-\x1f\x7f]+", " ", value)
    text = re.sub(r"\s+", " ", text).strip()
    if not 1 <= len(text) <= 200:
        raise RowError(BAD_SUBJECT, f"subject must be 1 to 200 characters, got {len(text)}")
    if text != value:
        fixes["text_trimmed"] += 1
    return text


# ---- order items ---------------------------------------------------------------------------------------------------

ITEM_RE = re.compile(r"\s*([A-Za-z0-9][A-Za-z0-9 _-]*?)\s*(?:x|X|\*|:|@)\s*(\d+(?:\.0+)?)\s*")


def parse_items(value: str, fixes: Counter[str]) -> list[dict[str, int | str]]:
    """`HS-ROPE-12 x 20 | hs_seal_tb:30` -> [{sku, qty}, ...]. The same sku listed twice is merged."""
    parts = [p for p in re.split(r"[|;,]", value) if p.strip()]
    if not parts:
        raise RowError(BAD_ITEMS, "no order lines")
    merged: dict[str, int] = {}
    for part in parts:
        match = ITEM_RE.fullmatch(part)
        if match is None:
            raise RowError(BAD_ITEMS, f"cannot read order line {part.strip()!r}")
        sku = clean_sku(match.group(1), fixes)
        qty = clean_quantity(match.group(2), fixes)
        if sku in merged:
            fixes["duplicate_lines_merged"] += 1
        merged[sku] = merged.get(sku, 0) + qty
    return [{"sku": sku, "qty": qty} for sku, qty in merged.items()]
