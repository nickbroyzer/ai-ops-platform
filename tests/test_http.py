"""The real server over Streamable HTTP on a local port: token auth and logging end to end."""

import httpx2
import pytest
from mcp import Client
from mcp.client.oauth import BearerAuth

pytestmark = pytest.mark.anyio

INIT = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}},
}
HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


def test_health_check_is_open_and_says_nothing_else(live_server):
    response = httpx2.get(f"{live_server['base']}/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


@pytest.mark.parametrize("auth_header", [None, "Bearer wrong-token-0000000000000000", "Basic abc"])
def test_mcp_endpoint_refuses_missing_or_wrong_token(live_server, auth_header, audit_records):
    headers = dict(HEADERS)
    if auth_header:
        headers["Authorization"] = auth_header
    call = {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "list_orders", "arguments": {}}}
    for body in (INIT, call):
        response = httpx2.post(live_server["url"], json=body, headers=headers)
        assert response.status_code == 401
        assert "error" in response.json()
    assert audit_records() == []  # refused before reaching any tool


async def test_tools_work_over_streamable_http_with_token(live_server, audit_records):
    async with Client(live_server["url"], auth=BearerAuth(live_server["token"])) as client:
        names = {t.name for t in (await client.list_tools()).tools}
        order = await client.call_tool("get_order", {"order_id": "SO-50006"})
        ticket = await client.call_tool(
            "create_support_ticket",
            {"idempotency_key": "http-test-0001", "customer_id": "C-1005", "subject": "Tarp delivery window"},
        )
    assert len(names) == 7
    assert order.structured_content["customer_name"] == "Lantern Street Builders (FAKE)"
    assert ticket.structured_content["created"] is True

    records = audit_records()
    assert [r["tool"] for r in records] == ["get_order", "create_support_ticket"]
    assert {r["client_id"] for r in records} == {"harbor-ops-client"}
    assert all(r["outcome"] == "ok" for r in records)
