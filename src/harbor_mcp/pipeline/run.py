"""Extract -> validate -> clean -> reject -> load, with a run report.

Order of work per source: read every row; repair what can be repaired (clean.py); check the repaired row against
the schema (schema.py) and against reference data (customers, products, orders already in the store); drop repeats
of an id already seen in the same file; load the survivors with an insert-if-absent write (Backend.put_new).

Why a second run changes nothing: every record is keyed by its id, a load only inserts ids that are not in the
store, a record that is already there and identical is counted as `already_present`, and one that is there but
different is rejected (`conflicts_with_loaded_record`), never overwritten.
"""

from __future__ import annotations

import csv
import json
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from harbor_mcp.pipeline import clean as c
from harbor_mcp.pipeline.schema import MODELS
from harbor_mcp.store import KINDS, SAMPLE_KEYS, Backend

SOURCES = {  # name -> (file name, entity kind)
    "orders": ("orders.csv", "ORDER"),
    "invoices": ("invoices.csv", "INVOICE"),
    "tickets": ("tickets.jsonl", "TICKET"),
}
UNREADABLE_ROW = "unreadable_row"
MONEY_TOLERANCE = 0.01


# ---- report --------------------------------------------------------------------------------------------------------


@dataclass
class SourceReport:
    rows_in: int = 0
    cleaned: int = 0  # rows that passed every check and are ready to load
    rejected: Counter[str] = field(default_factory=Counter)
    fixes: Counter[str] = field(default_factory=Counter)
    loaded: int = 0  # rows that were new to the store
    already_present: int = 0  # identical record already in the store (a re-run)

    @property
    def rejected_total(self) -> int:
        return sum(self.rejected.values())


@dataclass
class RunReport:
    target: str
    source_dir: str
    sources: dict[str, SourceReport] = field(default_factory=dict)

    def total(self, attr: str) -> int:
        return sum(getattr(s, attr) if attr != "rejected" else s.rejected_total for s in self.sources.values())

    def to_dict(self) -> dict[str, Any]:
        return {
            "target": self.target,
            "source_dir": self.source_dir,
            "totals": {k: self.total(k) for k in ("rows_in", "cleaned", "rejected", "loaded", "already_present")},
            "sources": {
                name: {
                    "rows_in": s.rows_in,
                    "cleaned": s.cleaned,
                    "rejected": s.rejected_total,
                    "rejected_by_reason": dict(sorted(s.rejected.items())),
                    "repairs": dict(sorted(s.fixes.items())),
                    "loaded": s.loaded,
                    "already_present": s.already_present,
                }
                for name, s in self.sources.items()
            },
        }

    def to_text(self) -> str:
        lines = [
            "HARBOR SUPPLY PIPELINE RUN REPORT  (all data is FICTIONAL)",
            f"target: {self.target}    source: {self.source_dir}",
            "",
            f"{'source':<10}{'rows in':>9}{'cleaned':>9}{'rejected':>10}{'loaded':>8}{'already there':>15}",
        ]
        for name, s in self.sources.items():
            lines.append(f"{name:<10}{s.rows_in:>9}{s.cleaned:>9}{s.rejected_total:>10}{s.loaded:>8}{s.already_present:>15}")
        lines.append(
            f"{'TOTAL':<10}{self.total('rows_in'):>9}{self.total('cleaned'):>9}{self.total('rejected'):>10}"
            f"{self.total('loaded'):>8}{self.total('already_present'):>15}"
        )
        lines += ["", "rejected, by reason:"]
        for name, s in self.sources.items():
            for reason, n in sorted(s.rejected.items(), key=lambda kv: (-kv[1], kv[0])):
                lines.append(f"  {name:<10}{reason:<30}{n:>4}")
        if self.total("rejected") == 0:
            lines.append("  (none)")
        lines += ["", "repaired before loading (rows changed, by rule):"]
        for name, s in self.sources.items():
            for rule, n in sorted(s.fixes.items(), key=lambda kv: (-kv[1], kv[0])):
                lines.append(f"  {name:<10}{rule:<30}{n:>4}")
        return "\n".join(lines)


# ---- extract -------------------------------------------------------------------------------------------------------


def extract(path: Path) -> list[tuple[int, dict[str, Any] | None, str]]:
    """Read a source file into (row number, raw fields, raw text). Unreadable rows come back with fields None."""
    rows: list[tuple[int, dict[str, Any] | None, str]] = []
    text = path.read_text(encoding="utf-8-sig")
    if path.suffix == ".csv":
        reader = csv.reader(text.splitlines())
        header: list[str] | None = None
        for number, cells in enumerate(reader, start=1):
            if not any(cell.strip() for cell in cells):
                continue
            if header is None:
                header = [h.strip().lower() for h in cells]
                continue
            raw_text = ",".join(cells)
            if len(cells) > len(header):
                rows.append((number, None, raw_text))
            else:
                rows.append((number, dict(zip(header, cells + [""] * (len(header) - len(cells)), strict=True)), raw_text))
    else:
        for number, line in enumerate(text.splitlines(), start=1):
            if not line.strip():
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                rows.append((number, None, line))
                continue
            rows.append((number, {str(k).strip().lower(): v for k, v in obj.items()} if isinstance(obj, dict) else None, line))
    return rows


# ---- transform: one function per source ----------------------------------------------------------------------------


def _get(raw: dict[str, Any], name: str) -> str | None:
    return c.blank_to_none(raw.get(name))


def _req(raw: dict[str, Any], name: str) -> str:
    return c.require(_get(raw, name), name)


def transform_order(raw: dict[str, Any], fixes: Counter[str]) -> dict[str, Any]:
    record = {
        "order_id": c.clean_id(_req(raw, "order_id"), "order_id", fixes),
        "customer_id": c.clean_id(_req(raw, "customer_id"), "customer_id", fixes),
        "order_date": c.clean_date(_req(raw, "order_date"), "order_date", fixes),
        "status": c.clean_enum(_req(raw, "status"), c.ORDER_STATUS_ALIASES, "status", c.BAD_STATUS, fixes),
        "lines": c.parse_items(_req(raw, "items"), fixes),
    }
    stated = _get(raw, "stated_total")
    record["_stated_total"] = c.clean_amount(stated, "stated_total", fixes) if stated is not None else None
    return record


def transform_invoice(raw: dict[str, Any], fixes: Counter[str]) -> dict[str, Any]:
    return {
        "invoice_id": c.clean_id(_req(raw, "invoice_id"), "invoice_id", fixes),
        "order_id": c.clean_id(_req(raw, "order_id"), "order_id", fixes),
        "customer_id": c.clean_id(_req(raw, "customer_id"), "customer_id", fixes),
        "amount": c.clean_amount(_req(raw, "amount"), "amount", fixes),
        "due_date": c.clean_date(_req(raw, "due_date"), "due_date", fixes),
        "status": c.clean_enum(_req(raw, "status"), c.INVOICE_STATUS_ALIASES, "status", c.BAD_STATUS, fixes),
    }


def transform_ticket(raw: dict[str, Any], fixes: Counter[str]) -> dict[str, Any]:
    order_id = _get(raw, "order_id")
    return {
        "ticket_id": c.clean_id(_req(raw, "ticket_id"), "ticket_id", fixes),
        "customer_id": c.clean_id(_req(raw, "customer_id"), "customer_id", fixes),
        "order_id": c.clean_id(order_id, "order_id", fixes) if order_id is not None else None,
        "subject": c.clean_subject(_req(raw, "subject"), fixes),
        "status": c.clean_enum(_req(raw, "status"), c.TICKET_STATUS_ALIASES, "status", c.BAD_STATUS, fixes),
        "priority": c.clean_priority(_get(raw, "priority"), fixes),
        "opened": c.clean_date(_req(raw, "opened"), "opened", fixes),
    }


TRANSFORMS = {"ORDER": transform_order, "INVOICE": transform_invoice, "TICKET": transform_ticket}


# ---- validate against reference data -------------------------------------------------------------------------------


class Reference:
    """Customers, products and orders as the store has them right now (orders grow as orders load)."""

    def __init__(self, backend: Backend) -> None:
        self.backend = backend
        self.customers = backend.items("CUSTOMER")
        self.prices = {sku: p["unit_price"] for sku, p in backend.items("PRODUCT").items()}

    def order_total(self, lines: list[dict[str, Any]]) -> float:
        return round(sum(self.prices[line["sku"]] * line["qty"] for line in lines), 2)

    def check(self, kind: str, rec: dict[str, Any], stated_total: float | None) -> None:
        if rec["customer_id"] not in self.customers:
            raise c.RowError(c.UNKNOWN_CUSTOMER, f"customer {rec['customer_id']} is not in the customer list")
        if kind == "ORDER":
            for line in rec["lines"]:
                if line["sku"] not in self.prices:
                    raise c.RowError(c.UNKNOWN_SKU, f"sku {line['sku']} is not in the product catalog")
            total = self.order_total(rec["lines"])
            if stated_total is not None and abs(stated_total - total) > MONEY_TOLERANCE:
                raise c.RowError(c.TOTAL_MISMATCH, f"stated total {stated_total:.2f} but the lines add up to {total:.2f}")
        elif kind == "INVOICE":
            order = self.backend.get("ORDER", rec["order_id"])
            if order is None:
                raise c.RowError(c.UNKNOWN_ORDER, f"order {rec['order_id']} is not in the store")
            if order["customer_id"] != rec["customer_id"]:
                raise c.RowError(c.ORDER_CUSTOMER_MISMATCH, f"order {rec['order_id']} belongs to {order['customer_id']}")
            total = self.order_total(order["lines"])
            if abs(rec["amount"] - total) > MONEY_TOLERANCE:
                raise c.RowError(c.INVOICE_TOTAL_MISMATCH, f"invoice amount {rec['amount']:.2f} but the order totals {total:.2f}")
        elif rec["order_id"] is not None:
            order = self.backend.get("ORDER", rec["order_id"])
            if order is None:
                raise c.RowError(c.UNKNOWN_ORDER, f"order {rec['order_id']} is not in the store")
            if order["customer_id"] != rec["customer_id"]:
                raise c.RowError(c.ORDER_CUSTOMER_MISMATCH, f"order {rec['order_id']} belongs to {order['customer_id']}")


# ---- the run -------------------------------------------------------------------------------------------------------


def _schema_error(exc: ValidationError) -> c.RowError:
    first = exc.errors()[0]
    where = ".".join(str(p) for p in first["loc"])
    return c.RowError(c.SCHEMA_VIOLATION, f"{where}: {first['msg']}")


def process_source(
    name: str, path: Path, backend: Backend, reference: Reference, rejects: list[dict[str, Any]]
) -> SourceReport:
    _, kind = SOURCES[name]
    report = SourceReport()
    id_field = KINDS[kind]
    accepted: dict[str, tuple[int, dict[str, Any], str]] = {}  # id -> (row number, record, raw text)

    def reject(number: int, raw_text: str, err: c.RowError) -> None:
        report.rejected[err.code] += 1
        rejects.append({"source": name, "row": number, "reason": err.code, "detail": err.detail, "raw": raw_text})

    for number, raw, raw_text in extract(path):
        report.rows_in += 1
        if raw is None:
            reject(number, raw_text, c.RowError(UNREADABLE_ROW, "row is not valid CSV/JSON for this file"))
            continue
        row_fixes: Counter[str] = Counter()
        try:
            rec = TRANSFORMS[kind](raw, row_fixes)
            stated_total = rec.pop("_stated_total", None)
            try:
                MODELS[kind].model_validate(rec)
            except ValidationError as exc:
                raise _schema_error(exc) from exc
            reference.check(kind, rec, stated_total)
            rec_id = rec[id_field]
            if rec_id in accepted:
                first = accepted[rec_id][1]
                if first == rec:
                    raise c.RowError(c.DUPLICATE_ROW, f"{rec_id} already seen at row {accepted[rec_id][0]} (same content)")
                raise c.RowError(c.CONFLICTING_DUPLICATE, f"{rec_id} already seen at row {accepted[rec_id][0]} with different content")
        except c.RowError as err:
            reject(number, raw_text, err)
            continue
        report.fixes.update(row_fixes)  # count repairs only for rows that were kept
        accepted[rec_id] = (number, rec, raw_text)
    report.cleaned = len(accepted)

    for rec_id, (number, rec, raw_text) in accepted.items():
        if backend.put_new(kind, rec_id, rec):
            report.loaded += 1
            continue
        if backend.get(kind, rec_id) == rec:
            report.already_present += 1
        else:
            report.cleaned -= 1
            reject(number, raw_text, c.RowError(c.CONFLICTS_WITH_LOADED, f"{rec_id} is in the store with different content; not overwritten"))
    if kind == "TICKET" and accepted:
        backend.raise_ticket_counter(max(int(t.removeprefix("T-")) for t in accepted))
    return report


def run_pipeline(backend: Backend, source_dir: Path | str, out_dir: Path | str | None = None, target: str = "memory") -> RunReport:
    source_dir = Path(source_dir)
    report = RunReport(target=target, source_dir=str(source_dir))
    rejects: list[dict[str, Any]] = []
    for name, (filename, _kind) in SOURCES.items():
        # Reference data is re-read per source: orders loaded a moment ago are visible to invoices and tickets.
        report.sources[name] = process_source(name, source_dir / filename, backend, Reference(backend), rejects)
    if out_dir is not None:
        out = Path(out_dir)
        out.mkdir(parents=True, exist_ok=True)
        (out / "rejects.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rejects), encoding="utf-8")
        (out / "run-report.json").write_text(json.dumps(report.to_dict(), indent=2) + "\n", encoding="utf-8")
    return report


def export_dataset(backend: Backend, path: Path | str) -> None:
    """Write everything in the store as a harbor_supply.json-shaped file, so `HARBOR_MCP_DATA=<path> harbor-mcp` serves it."""
    data: dict[str, Any] = {"_notice": "FICTIONAL SAMPLE DATA plus rows loaded by the Harbor Supply data pipeline (also fictional)."}
    for kind, key in SAMPLE_KEYS.items():
        data[key] = [rec for _id, rec in sorted(backend.items(kind).items())]
    Path(path).write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
