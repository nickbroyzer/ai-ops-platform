"""The whole pipeline against generated messy files, on both store backends (memory and DynamoDB via moto)."""

import json
from pathlib import Path

import pytest

from harbor_mcp.pipeline.generate import generate
from harbor_mcp.pipeline.run import run_pipeline
from harbor_mcp.store import KINDS, HarborStore, load_sample

RAW_DIR = Path(__file__).resolve().parent.parent / "data" / "raw"


@pytest.fixture
def raw(tmp_path):
    planted = generate(tmp_path / "raw")
    return tmp_path / "raw", planted


def snapshot(store: HarborStore) -> dict:
    return {kind: store.backend.items(kind) for kind in KINDS}


def test_report_matches_what_the_generator_planted(store, raw):
    raw_dir, planted = raw
    report = run_pipeline(store.backend, raw_dir)
    expected = planted.to_dict()
    for name, src in report.sources.items():
        assert src.rows_in == expected[name]["rows_in"], name
        assert dict(src.rejected) == expected[name]["rejected_by_reason"], name
        assert src.loaded == expected[name]["loaded_first_run"], name
        assert src.already_present == expected[name]["already_present"], name
        assert src.cleaned == src.loaded + src.already_present
        assert src.rows_in == src.cleaned + src.rejected_total


def test_second_run_loads_zero_new_rows_and_changes_nothing(store, raw):
    raw_dir, _ = raw
    first = run_pipeline(store.backend, raw_dir)
    assert first.total("loaded") > 0
    after_first = snapshot(store)

    second = run_pipeline(store.backend, raw_dir)
    assert second.total("loaded") == 0
    assert second.total("rejected") == first.total("rejected")
    assert second.total("already_present") == first.total("cleaned")
    assert snapshot(store) == after_first


def test_every_reject_is_written_with_a_reason_and_the_raw_row(store, raw, tmp_path):
    raw_dir, planted = raw
    out = tmp_path / "out"
    report = run_pipeline(store.backend, raw_dir, out)
    rejects = [json.loads(line) for line in (out / "rejects.jsonl").read_text().splitlines()]
    assert len(rejects) == report.total("rejected")
    assert all(r["reason"] and r["detail"] and r["raw"] and r["source"] and r["row"] for r in rejects)
    by_reason = {}
    for r in rejects:
        by_reason[(r["source"], r["reason"])] = by_reason.get((r["source"], r["reason"]), 0) + 1
    assert by_reason == {k: v for k, v in planted.rejects.items()}
    saved = json.loads((out / "run-report.json").read_text())
    assert saved["totals"]["loaded"] == report.total("loaded")


def test_rejected_rows_are_not_in_the_store(store, raw):
    raw_dir, _ = raw
    run_pipeline(store.backend, raw_dir)
    orders = store.backend.items("ORDER")
    for rejected in ("SO-60104", "SO-60111", "SO-60112", "SO-60120", "SO-60113"):
        assert rejected not in orders
    assert "T-9206" not in store.backend.items("TICKET")


def test_repaired_rows_are_stored_in_the_clean_shape(store, raw):
    raw_dir, _ = raw
    run_pipeline(store.backend, raw_dir)
    order = store.backend.get("ORDER", "SO-60002")  # messy id, date and status in the source file
    assert set(order) == {"order_id", "customer_id", "order_date", "status", "lines"}
    assert order["order_date"].count("-") == 2 and order["status"] in {"processing", "shipped", "delivered", "backordered", "cancelled"}
    assert all(set(line) == {"sku", "qty"} and isinstance(line["qty"], int) for line in order["lines"])
    ticket = store.backend.get("TICKET", "T-9105")
    assert ticket["priority"] in {"low", "normal", "high"} and ticket["status"] in {"open", "closed"}


def test_existing_records_are_never_overwritten(store, raw):
    raw_dir, _ = raw
    before = store.backend.get("ORDER", "SO-50003")
    run_pipeline(store.backend, raw_dir)  # the file holds a different SO-50003
    assert store.backend.get("ORDER", "SO-50003") == before
    assert store.backend.get("TICKET", "T-9001")["subject"] == "Invoice amount question"


def test_seed_data_is_untouched_apart_from_additions(store, raw):
    raw_dir, _ = raw
    seed = {kind: store.backend.items(kind) for kind in KINDS}
    run_pipeline(store.backend, raw_dir)
    for kind in KINDS:
        for rec_id, rec in seed[kind].items():
            assert store.backend.get(kind, rec_id) == rec


def test_tickets_created_after_a_load_get_numbers_above_the_loaded_ones(store, raw):
    raw_dir, _ = raw
    run_pipeline(store.backend, raw_dir)
    highest = max(int(t.removeprefix("T-")) for t in store.backend.items("TICKET"))
    result = store.create_ticket(idempotency_key="after-pipeline-1", customer_id="C-1001", subject="Created after load")
    assert result.ticket["ticket_id"] == f"T-{highest + 1}"


def test_checked_in_sample_files_are_what_the_generator_writes(tmp_path):
    """data/raw is committed so people can read it; this fails if it drifts from the generator."""
    generate(tmp_path)
    for name in ("orders.csv", "invoices.csv", "tickets.jsonl", "EXPECTED.json", "FAKE-DATA-NOTICE.txt"):
        assert (tmp_path / name).read_text() == (RAW_DIR / name).read_text(), name


def test_missing_source_file_is_an_error_not_a_silent_empty_run(store, tmp_path):
    with pytest.raises(FileNotFoundError):
        run_pipeline(store.backend, tmp_path)


def test_sample_data_is_consistent_with_the_rules_the_pipeline_enforces():
    """Seed invoices equal their order totals, so the invoice-total rule is not stricter than real data."""
    sample = load_sample()
    prices = {p["sku"]: p["unit_price"] for p in sample["products"]}
    totals = {o["order_id"]: round(sum(prices[l["sku"]] * l["qty"] for l in o["lines"]), 2) for o in sample["orders"]}
    for inv in sample["invoices"]:
        assert inv["amount"] == totals[inv["order_id"]]
