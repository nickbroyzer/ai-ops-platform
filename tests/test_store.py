import json

import pytest

from harbor_mcp.store import DEFAULT_DATA_PATH, IdempotencyConflict, InvalidInput, NotFound


def test_sample_data_is_labeled_fake():
    raw = json.loads(DEFAULT_DATA_PATH.read_text(encoding="utf-8"))
    assert raw["_notice"].startswith("FICTIONAL SAMPLE DATA")
    assert all("(FAKE)" in c["name"] for c in raw["customers"])


def test_get_order_prices_lines_and_total(store):
    order = store.get_order("SO-50001")
    assert order["customer_id"] == "C-1001"
    assert [line["line_total"] for line in order["lines"]] == [490.0, 282.0]
    assert order["total"] == 772.0
    assert order["invoice"]["invoice_id"] == "INV-7001"


def test_get_order_unknown(store):
    with pytest.raises(NotFound):
        store.get_order("SO-00000")


def test_list_orders_filters(store):
    assert [o["order_id"] for o in store.list_orders(status="backordered")] == ["SO-50004", "SO-50010"]
    assert [o["order_id"] for o in store.list_orders(customer_id="C-1001")] == ["SO-50001", "SO-50005", "SO-50010"]
    with pytest.raises(InvalidInput):
        store.list_orders(status="lost")
    with pytest.raises(NotFound):
        store.list_orders(customer_id="C-9999")


def test_check_inventory_backorder_and_reorder(store):
    bolts = store.check_inventory("HS-BOLT-38")
    assert bolts["on_hand"] == 0
    assert bolts["below_reorder_point"] is True
    assert bolts["backordered_qty"] == 125  # SO-50004 (100) + SO-50010 (25)
    assert store.check_inventory("HS-ROPE-12")["below_reorder_point"] is False


def test_list_tickets_defaults_to_open(store):
    assert [t["ticket_id"] for t in store.list_tickets()] == ["T-9001", "T-9002"]
    assert [t["ticket_id"] for t in store.list_tickets(status=None)] == ["T-9001", "T-9002", "T-9003"]


def test_create_ticket_is_idempotent(store):
    args = dict(idempotency_key="retry-key-0001", customer_id="C-1004", subject="Bolts ETA?", order_id="SO-50004")
    first = store.create_ticket(**args)
    again = store.create_ticket(**args)
    assert first.created is True
    assert again.created is False
    assert again.ticket == first.ticket
    assert first.ticket["ticket_id"] == "T-9004"
    assert first.ticket["opened"] == "2026-12-18"
    assert len(store.list_tickets(status=None)) == 4


def test_create_ticket_key_reuse_with_different_request_is_refused(store):
    store.create_ticket(idempotency_key="retry-key-0002", customer_id="C-1001", subject="A")
    with pytest.raises(IdempotencyConflict):
        store.create_ticket(idempotency_key="retry-key-0002", customer_id="C-1001", subject="B")
    assert len(store.list_tickets(status=None)) == 4


@pytest.mark.parametrize(
    "overrides, error",
    [
        ({"idempotency_key": "short"}, InvalidInput),
        ({"subject": "   "}, InvalidInput),
        ({"priority": "urgent"}, InvalidInput),
        ({"customer_id": "C-9999"}, NotFound),
        ({"order_id": "SO-99999"}, NotFound),
        ({"order_id": "SO-50002"}, InvalidInput),  # belongs to C-1002, not C-1001
    ],
)
def test_create_ticket_validation(store, overrides, error):
    args = dict(idempotency_key="valid-key-0003", customer_id="C-1001", subject="Hello")
    args.update(overrides)
    with pytest.raises(error):
        store.create_ticket(**args)
    assert len(store.list_tickets(status=None)) == 3
