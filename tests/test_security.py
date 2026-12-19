"""Step 7: least-privilege tokens, rate limiting, and secret scrubbing in the audit log."""

import json
import logging

import httpx2
import pytest
from mcp import Client
from mcp.client.oauth import BearerAuth

from harbor_mcp.audit import scrub
from harbor_mcp.auth import StaticTokenVerifier
from harbor_mcp.ratelimit import RateLimitMiddleware, TokenBuckets, client_ip
from harbor_mcp.server import build_app, build_server
from tests.conftest import _free_port  # noqa: PLC2701

pytestmark = pytest.mark.anyio

HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json", "MCP-Protocol-Version": "2025-06-18"}
TICKET = {"idempotency_key": "scope-test-0001", "customer_id": "C-1005", "subject": "Tarp delivery window"}


def _call(live_server, token, name, arguments, rid=1):
    body = {"jsonrpc": "2.0", "id": rid, "method": "tools/call", "params": {"name": name, "arguments": arguments}}
    return httpx2.post(live_server["url"], json=body, headers={**HEADERS, "Authorization": f"Bearer {token}"})


# ---- least privilege: separate read and write tokens ------------------------------------------------------------------


async def test_read_token_can_read_but_cannot_create_a_ticket(live_server, audit_records):
    before = len(live_server["store"].backend.items("TICKET"))
    async with Client(live_server["url"], auth=BearerAuth(live_server["read_token"])) as client:
        order = await client.call_tool("get_order", {"order_id": "SO-50004"})
        denied = await client.call_tool("create_support_ticket", TICKET)
    assert not order.is_error and order.structured_content["total"] == 2758.0
    assert denied.is_error and "read-only" in denied.content[0].text
    assert len(live_server["store"].backend.items("TICKET")) == before  # nothing was written

    records = audit_records()
    assert [(r["tool"], r["client_id"], r["outcome"]) for r in records] == [
        ("get_order", "harbor-read-client", "ok"),
        ("create_support_ticket", "harbor-read-client", "tool_error"),
    ]
    assert records[1]["scopes"] == ["read"]


async def test_write_token_can_create_a_ticket(live_server):
    async with Client(live_server["url"], auth=BearerAuth(live_server["token"])) as client:
        result = await client.call_tool("create_support_ticket", TICKET)
    assert result.structured_content["created"] is True
    assert len(live_server["store"].backend.items("TICKET")) == 4  # 3 seed tickets + the new one


async def test_every_tool_that_is_not_read_only_refuses_the_read_token(live_server):
    """If someone adds a write tool and forgets the scope check, this fails."""
    async with Client(live_server["url"], auth=BearerAuth(live_server["read_token"])) as client:
        tools = (await client.list_tools()).tools
        write_tools = [t for t in tools if not (t.annotations and t.annotations.read_only_hint)]
        assert [t.name for t in write_tools] == ["create_support_ticket"]
        before = len(live_server["store"].backend.items("TICKET"))
        for tool in write_tools:
            args = {k: "C-1005" if "customer" in k else "x" * 12 for k in tool.input_schema["required"]}
            assert (await client.call_tool(tool.name, args)).is_error
    assert len(live_server["store"].backend.items("TICKET")) == before


@pytest.mark.parametrize("which", ["token", "read_token"])
def test_wrong_and_missing_tokens_still_get_401(live_server, which):
    assert live_server[which]  # both exist
    for header in (None, "Bearer " + "z" * 43, "Bearer " + live_server[which][:-1]):
        headers = dict(HEADERS) | ({"Authorization": header} if header else {})
        r = httpx2.post(live_server["url"], json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, headers=headers)
        assert r.status_code == 401


def test_the_read_token_must_differ_from_the_write_token_and_be_long_enough():
    with pytest.raises(ValueError, match="must differ"):
        StaticTokenVerifier("a" * 40, "a" * 40)
    with pytest.raises(ValueError, match="at least"):
        StaticTokenVerifier("a" * 40, "short")
    with pytest.raises(ValueError, match="at least"):
        StaticTokenVerifier("short")


async def test_server_without_a_read_token_still_works_with_the_write_token(store):
    """Backwards compatible with the single-token deployments: the one token keeps full access."""
    verifier = StaticTokenVerifier("w" * 40)
    assert (await verifier.verify_token("w" * 40)).scopes == ["read", "write"]
    assert await verifier.verify_token("r" * 40) is None


def test_in_process_server_without_auth_keeps_the_write_tool_for_tests(store):
    assert build_server(store, token=None) is not None  # token=None is the documented test-only mode


# ---- secret scrubbing in the audit log ---------------------------------------------------------------------------------


def test_scrub_replaces_secrets_in_nested_values():
    out = scrub({"a": "x SECRET-TOKEN-VALUE y", "b": ["SECRET-TOKEN-VALUE"], "c": 3}, ("SECRET-TOKEN-VALUE",))
    assert json.dumps(out) == '{"a": "x [REDACTED] y", "b": ["[REDACTED]"], "c": 3}'


async def test_a_token_pasted_into_a_tool_argument_never_reaches_the_audit_log(live_server, audit_records, caplog):
    secret = live_server["token"]
    async with Client(live_server["url"], auth=BearerAuth(secret)) as client:
        result = await client.call_tool("get_order", {"order_id": secret})
    assert result.is_error  # not found (it is returned to the caller who sent it; the log is the concern here)
    logged = json.dumps(audit_records())
    assert secret not in logged and "[REDACTED]" in logged
    assert secret not in caplog.text


# ---- rate limiting -----------------------------------------------------------------------------------------------------


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def test_bucket_allows_a_burst_then_refuses_then_refills():
    clock = Clock()
    buckets = TokenBuckets(per_minute=60, burst=3, clock=clock)  # 1 token per second, burst of 3
    assert [buckets.take("a") for _ in range(3)] == [0.0, 0.0, 0.0]
    wait = buckets.take("a")
    assert 0.9 < wait <= 1.0  # empty: about one second until the next token
    assert buckets.take("b") == 0.0  # another caller has its own bucket
    clock.now += 1.0
    assert buckets.take("a") == 0.0  # refilled one token
    assert buckets.take("a") > 0.0
    clock.now += 60
    assert [buckets.take("a") for _ in range(3)] == [0.0, 0.0, 0.0]  # refills only up to the burst
    assert buckets.take("a") > 0.0


def test_client_ip_uses_the_last_forwarded_hop_not_a_header_the_caller_can_forge():
    scope = {"type": "http", "headers": [(b"x-forwarded-for", b"6.6.6.6, 203.0.113.9")], "client": ("10.0.0.1", 1)}
    assert client_ip(scope) == "203.0.113.9"
    assert client_ip({"type": "http", "headers": [], "client": ("10.0.0.1", 1)}) == "10.0.0.1"


@pytest.fixture
def limited_server(store):
    """The real app on a real port with a tiny allowance: 5 requests in a burst, then 1 every 6 seconds."""
    import threading
    import time

    import uvicorn

    port = _free_port()
    app = build_app(store, token="w" * 40, read_token="r" * 40, host="127.0.0.1", port=port, rate_per_minute=10, rate_burst=5)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{port}"
    for _ in range(200):
        try:
            if httpx2.get(f"{base}/healthz").status_code == 200:
                break
        except httpx2.TransportError:
            time.sleep(0.05)
    yield {"base": base, "url": f"{base}/mcp"}
    server.should_exit = True
    thread.join(timeout=10)


def test_flooding_the_mcp_endpoint_gets_429_with_retry_after(limited_server, caplog):
    caplog.set_level(logging.WARNING, logger="harbor_mcp.audit")
    ping = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    codes = [
        httpx2.post(limited_server["url"], json=ping, headers={**HEADERS, "Authorization": "Bearer " + "r" * 40}).status_code
        for _ in range(8)
    ]
    assert codes[:5] == [200] * 5  # the burst is served
    assert codes[5:] == [429] * 3  # then refused
    refused = httpx2.post(limited_server["url"], json=ping, headers={**HEADERS, "Authorization": "Bearer " + "r" * 40})
    assert refused.status_code == 429
    assert int(refused.headers["retry-after"]) >= 1
    assert refused.json()["error"] == "rate_limited"
    assert any('"event": "rate_limited"' in r.getMessage() for r in caplog.records)
    assert "r" * 40 not in caplog.text


def test_unauthenticated_flood_is_limited_too_and_a_new_made_up_token_gets_no_fresh_allowance(limited_server):
    ping = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    codes = [
        httpx2.post(limited_server["url"], json=ping, headers={**HEADERS, "Authorization": f"Bearer made-up-{i:030d}"}).status_code
        for i in range(8)
    ]
    assert codes[:5] == [401] * 5  # refused by auth, but counted
    assert codes[5:] == [429] * 3  # a different fake token each time does not help


def test_health_check_is_never_rate_limited(limited_server):
    assert all(httpx2.get(f"{limited_server['base']}/healthz").status_code == 200 for _ in range(30))


def test_the_limiter_wraps_the_whole_app_through_the_asgi_interface():
    """Unit-level: a request over the allowance never reaches the inner app."""
    import asyncio

    seen: list[str] = []

    async def inner(scope, receive, send):
        seen.append(scope["path"])
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    app = RateLimitMiddleware(inner, per_minute=60, burst=2, clock=Clock())
    sent: list[dict] = []

    async def send(message):
        sent.append(message)

    async def receive():
        return {"type": "http.request"}

    scope = {"type": "http", "path": "/mcp", "headers": [], "client": ("1.2.3.4", 5)}
    for _ in range(4):
        asyncio.run(app(scope, receive, send))
    statuses = [m["status"] for m in sent if m["type"] == "http.response.start"]
    assert statuses == [200, 200, 429, 429]
    assert seen == ["/mcp", "/mcp"]


@pytest.fixture
def scrubbing_installed():
    from harbor_mcp.audit import install_secret_scrubbing

    original = logging.getLogRecordFactory()
    yield install_secret_scrubbing
    logging.setLogRecordFactory(original)


async def test_the_mcp_sdks_own_error_log_cannot_carry_a_token_either(live_server, caplog, scrubbing_installed):
    """Found live on AWS: the SDK logs `Tool 'get_order' failed: ... No order '<token>'` on its own logger."""
    secret = live_server["token"]
    caplog.set_level(logging.INFO, logger="mcp")
    async with Client(live_server["url"], auth=BearerAuth(secret)) as client:
        before = await client.call_tool("get_order", {"order_id": secret})
    assert before.is_error and any("failed" in r.getMessage() for r in caplog.records)  # the SDK did log the failure
    assert secret in caplog.text  # without scrubbing, the token IS in the log (this is the bug)
    caplog.clear()
    scrubbing_installed((secret, live_server["read_token"]))
    async with Client(live_server["url"], auth=BearerAuth(secret)) as client:
        await client.call_tool("get_order", {"order_id": secret})
    assert any("failed" in r.getMessage() for r in caplog.records)
    assert secret not in caplog.text and "[REDACTED]" in caplog.text
