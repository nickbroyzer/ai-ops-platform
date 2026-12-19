"""The five MCP tools, called through the MCP SDK client against the server in-process."""

import pytest
from mcp import Client

from harbor_mcp.server import build_server

pytestmark = pytest.mark.anyio

READ_TOOLS = {"get_order", "list_orders", "check_inventory", "list_inventory", "list_invoices", "list_support_tickets"}
WRITE_TOOLS = {"create_support_ticket"}


@pytest.fixture
def server(store):
    return build_server(store, token=None)


async def test_lists_six_read_tools_and_one_write_tool(server):
    async with Client(server) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}
    assert set(tools) == READ_TOOLS | WRITE_TOOLS
    for name in READ_TOOLS:
        assert tools[name].annotations.read_only_hint is True
    assert tools["create_support_ticket"].annotations.read_only_hint is False
    assert "idempotency_key" in tools["create_support_ticket"].input_schema["required"]


async def test_read_tools_return_data(server):
    async with Client(server) as client:
        order = await client.call_tool("get_order", {"order_id": "SO-50004"})
        orders = await client.call_tool("list_orders", {"status": "backordered"})
        stock = await client.call_tool("check_inventory", {"sku": "HS-BOLT-38"})
        tickets = await client.call_tool("list_support_tickets", {"customer_id": "C-1004"})
    assert not any(r.is_error for r in (order, orders, stock, tickets))
    assert order.structured_content["total"] == 2758.0
    assert orders.structured_content["count"] == 2
    assert stock.structured_content["backordered_qty"] == 125
    assert [t["ticket_id"] for t in tickets.structured_content["tickets"]] == ["T-9002"]


async def test_unknown_id_is_a_readable_tool_error(server):
    async with Client(server) as client:
        result = await client.call_tool("get_order", {"order_id": "SO-00000"})
    assert result.is_error
    assert "No order 'SO-00000'" in result.content[0].text


async def test_write_tool_retry_with_same_key_does_not_duplicate(server, store):
    args = {"idempotency_key": "agent-run-42-step-3", "customer_id": "C-1002", "subject": "Invoice INV-7002 dispute"}
    async with Client(server) as client:
        first = await client.call_tool("create_support_ticket", args)
        retry = await client.call_tool("create_support_ticket", args)
        clash = await client.call_tool("create_support_ticket", {**args, "subject": "Something else"})
    assert first.structured_content["created"] is True
    assert retry.structured_content == {"created": False, "ticket": first.structured_content["ticket"]}
    assert clash.is_error and "already used" in clash.content[0].text
    assert len(store.list_tickets(status=None)) == 4


async def test_every_tool_call_is_audit_logged(server, audit_records):
    async with Client(server) as client:
        await client.list_tools()
        await client.call_tool("check_inventory", {"sku": "HS-PAIL-5"})
        await client.call_tool("check_inventory", {"sku": "NOPE"})
        await client.call_tool(
            "create_support_ticket", {"idempotency_key": "log-test-0001", "customer_id": "C-1003", "subject": "Hi"}
        )
    records = audit_records()
    assert [(r["tool"], r["outcome"]) for r in records] == [
        ("check_inventory", "ok"),
        ("check_inventory", "tool_error"),
        ("create_support_ticket", "ok"),
    ]
    assert records[1]["arguments"] == {"sku": "NOPE"}
    assert "No product 'NOPE'" in records[1]["error"]
    assert all(r["event"] == "tool_call" and r["duration_ms"] >= 0 and r["ts"] for r in records)


async def test_list_inventory_and_invoices(server):
    async with Client(server) as client:
        low = await client.call_tool("list_inventory", {"below_reorder_only": True})
        everything = await client.call_tool("list_inventory", {})
        overdue = await client.call_tool("list_invoices", {"status": "overdue"})
        bad = await client.call_tool("list_invoices", {"status": "late"})
    assert [i["sku"] for i in low.structured_content["items"]] == ["HS-BOLT-38", "HS-FEND-L", "HS-LAMP-LED"]
    assert everything.structured_content["count"] == 8
    assert [i["invoice_id"] for i in overdue.structured_content["invoices"]] == ["INV-7002", "INV-7003"]
    assert bad.is_error
