"""After the pipeline loads, the MCP tools return the new data (same store object, both backends)."""

import pytest
from mcp import Client

from harbor_mcp.pipeline.generate import generate
from harbor_mcp.pipeline.run import run_pipeline
from harbor_mcp.server import build_server

pytestmark = pytest.mark.anyio


@pytest.fixture
def loaded_store(store, tmp_path):
    generate(tmp_path / "raw")
    run_pipeline(store.backend, tmp_path / "raw")
    return store


async def test_get_order_returns_a_pipeline_loaded_order(loaded_store):
    async with Client(build_server(loaded_store, token=None)) as client:
        result = await client.call_tool("get_order", {"order_id": "SO-60001"})
    assert not result.is_error
    order = result.structured_content
    assert order["order_id"] == "SO-60001" and order["status"] == "processing"
    assert order["customer_id"] == "C-1001"
    assert order["total"] == round(sum(line["line_total"] for line in order["lines"]), 2) > 0
    assert order["invoice"]["invoice_id"] == "INV-7101"  # the loaded invoice is attached to the loaded order
    assert order["invoice"]["amount"] == order["total"]


async def test_list_orders_includes_loaded_orders_and_a_rejected_one_is_absent(loaded_store):
    async with Client(build_server(loaded_store, token=None)) as client:
        everything = await client.call_tool("list_orders", {})
        missing = await client.call_tool("get_order", {"order_id": "SO-60104"})  # rejected: bad date
    ids = {o["order_id"] for o in everything.structured_content["orders"]}
    assert {"SO-60001", "SO-60024", "SO-50001"} <= ids
    assert "SO-60104" not in ids
    assert missing.is_error


async def test_support_tickets_include_loaded_tickets(loaded_store):
    async with Client(build_server(loaded_store, token=None)) as client:
        result = await client.call_tool("list_support_tickets", {"status": None})
    ids = {t["ticket_id"] for t in result.structured_content["tickets"]}
    assert {"T-9101", "T-9118", "T-9001"} <= ids
    assert "T-9206" not in ids


async def test_new_ticket_through_the_write_tool_does_not_collide_with_loaded_ids(loaded_store):
    async with Client(build_server(loaded_store, token=None)) as client:
        result = await client.call_tool(
            "create_support_ticket",
            {"idempotency_key": "agent-after-load-1", "customer_id": "C-1001", "subject": "Created after the pipeline"},
        )
    assert not result.is_error
    assert result.structured_content["ticket"]["ticket_id"] == "T-9119"


async def test_rerunning_the_pipeline_does_not_change_what_the_tools_return(loaded_store, tmp_path):
    async with Client(build_server(loaded_store, token=None)) as client:
        before = (await client.call_tool("list_orders", {})).structured_content
        run_pipeline(loaded_store.backend, tmp_path / "raw")
        after = (await client.call_tool("list_orders", {})).structured_content
    assert before == after
