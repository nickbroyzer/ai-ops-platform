"""Harbor Supply MCP server (FICTIONAL client, sample data only).

Six read tools and one write tool over Streamable HTTP, behind bearer tokens with two scopes (read, write),
rate-limited, with every tool call written to the audit log.

Run locally:
    HARBOR_MCP_TOKEN=... uv run harbor-mcp
"""

from __future__ import annotations

import logging
import os
import sys
from typing import Any

from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp_types import ToolAnnotations
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse

from harbor_mcp.audit import AUDIT_LOGGER_NAME, ToolCallAuditMiddleware, install_secret_scrubbing
from harbor_mcp.auth import WRITE_SCOPE, StaticTokenVerifier
from harbor_mcp.ratelimit import RateLimitMiddleware, settings_from_env
from harbor_mcp.store import HarborStore, IdempotencyConflict, InvalidInput, NotFound

SERVER_NAME = "harbor-supply"
MCP_PATH = "/mcp"

INSTRUCTIONS = (
    "Ops tools for Harbor Supply, a FICTIONAL regional distributor. All data is made-up sample data. "
    "Use the read tools to look up orders, inventory and support tickets. "
    "create_support_ticket writes; always send a fresh idempotency_key per new ticket and reuse it only to retry."
)

READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False)


def _run(fn, *args: Any, **kwargs: Any) -> Any:
    """Turn store errors into MCP tool errors the model can read."""
    try:
        return fn(*args, **kwargs)
    except (NotFound, InvalidInput, IdempotencyConflict) as exc:
        raise ToolError(str(exc)) from exc


def _require_write_scope(enforced: bool) -> None:
    """Least privilege: a write tool runs only for a token that carries the `write` scope (the read token does not)."""
    if not enforced:
        return
    access = get_access_token()
    if access is None or WRITE_SCOPE not in access.scopes:
        raise ToolError("Permission denied: this token is read-only. Writing needs the write token.")


def build_server(
    store: HarborStore,
    *,
    token: str | None,
    read_token: str | None = None,
    public_url: str = "http://127.0.0.1:8000",
) -> MCPServer:
    """Build the server. `token` is the write token; `read_token` (optional) is a second token that can only read.
    `token=None` turns auth off; only tests do that, in-process."""
    auth_kwargs: dict[str, Any] = {}
    verifier = StaticTokenVerifier(token, read_token) if token is not None else None
    if verifier is not None:
        auth_kwargs = {
            "token_verifier": verifier,
            "auth": AuthSettings(
                issuer_url=public_url,
                resource_server_url=f"{public_url.rstrip('/')}{MCP_PATH}",
                validate_token_resource=False,
            ),
        }

    mcp = MCPServer(
        SERVER_NAME,
        title="Harbor Supply ops (fictional demo data)",
        instructions=INSTRUCTIONS,
        version="0.1.0",
        middleware=[ToolCallAuditMiddleware(secrets=verifier.secrets if verifier else ())],
        **auth_kwargs,
    )

    @mcp.tool(annotations=READ_ONLY)
    def get_order(order_id: str) -> dict[str, Any]:
        """Get one order by id (e.g. SO-50004): customer, status, priced lines, total and its invoice if any."""
        return _run(store.get_order, order_id)

    @mcp.tool(annotations=READ_ONLY)
    def list_orders(customer_id: str | None = None, status: str | None = None) -> dict[str, Any]:
        """List orders, optionally filtered by customer_id (e.g. C-1001) and/or status
        (processing, shipped, delivered, backordered, cancelled)."""
        orders = _run(store.list_orders, customer_id=customer_id, status=status)
        return {"count": len(orders), "orders": orders}

    @mcp.tool(annotations=READ_ONLY)
    def check_inventory(sku: str) -> dict[str, Any]:
        """Stock for one SKU (e.g. HS-BOLT-38): on hand, reorder point, whether it is below it,
        and how many units are on backorder."""
        return _run(store.check_inventory, sku)

    @mcp.tool(annotations=READ_ONLY)
    def list_inventory(below_reorder_only: bool = False) -> dict[str, Any]:
        """Stock for every SKU: on hand, reorder point and whether it is below it.
        Set below_reorder_only=true to list only the low-stock SKUs."""
        items = _run(store.list_inventory, below_reorder_only=below_reorder_only)
        return {"count": len(items), "items": items}

    @mcp.tool(annotations=READ_ONLY)
    def list_invoices(status: str | None = None, customer_id: str | None = None) -> dict[str, Any]:
        """List invoices (amount, due date, status), optionally filtered by status
        (open, paid, overdue) and/or customer_id (e.g. C-1002)."""
        invoices = _run(store.list_invoices, status=status, customer_id=customer_id)
        return {"count": len(invoices), "invoices": invoices}

    @mcp.tool(annotations=READ_ONLY)
    def list_support_tickets(customer_id: str | None = None, status: str | None = "open") -> dict[str, Any]:
        """List support tickets, optionally for one customer. status is open (default), closed, or null for all."""
        tickets = _run(store.list_tickets, customer_id=customer_id, status=status)
        return {"count": len(tickets), "tickets": tickets}

    @mcp.tool(annotations=WRITE)
    def create_support_ticket(
        idempotency_key: str,
        customer_id: str,
        subject: str,
        priority: str = "normal",
        order_id: str | None = None,
    ) -> dict[str, Any]:
        """Open a support ticket for a customer. idempotency_key (8-128 chars) makes retries safe:
        the same key with the same request returns the original ticket with created=false;
        the same key with a different request is refused. priority is low, normal or high."""
        _require_write_scope(verifier is not None)
        result = _run(
            store.create_ticket,
            idempotency_key=idempotency_key,
            customer_id=customer_id,
            subject=subject,
            priority=priority,
            order_id=order_id,
        )
        return {"created": result.created, "ticket": result.ticket}

    @mcp.custom_route("/healthz", methods=["GET"])
    async def healthz(_: Request) -> JSONResponse:
        return JSONResponse({"status": "ok"})

    return mcp


def build_app(
    store: HarborStore,
    *,
    token: str,
    read_token: str | None = None,
    host: str = "127.0.0.1",
    port: int = 8000,
    public_url: str | None = None,
    rate_per_minute: float | None = None,
    rate_burst: int | None = None,
) -> Starlette:
    """The ASGI app: Streamable HTTP at /mcp, stateless so it can run on Lambda or several replicas.
    Rate limited per caller (defaults in ratelimit.py, or HARBOR_MCP_RATE_PER_MINUTE / HARBOR_MCP_RATE_BURST)."""
    url = public_url or f"http://{host}:{port}"
    mcp = build_server(store, token=token, read_token=read_token, public_url=url)
    app = mcp.streamable_http_app(
        streamable_http_path=MCP_PATH,
        stateless_http=True,
        json_response=True,
        host=host,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=host in {"127.0.0.1", "localhost"},
            allowed_hosts=[f"{host}:{port}", f"localhost:{port}", f"127.0.0.1:{port}"],
            allowed_origins=[f"http://{host}:{port}", f"http://localhost:{port}", f"http://127.0.0.1:{port}"],
        ),
    )
    limits = settings_from_env(dict(os.environ))
    if rate_per_minute is not None:
        limits["per_minute"] = rate_per_minute
    if rate_burst is not None:
        limits["burst"] = rate_burst
    known = {token: "write", **({read_token: "read"} if read_token else {})}
    app.add_middleware(RateLimitMiddleware, known_tokens=known, **limits)
    return app


def configure_logging() -> None:
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter("%(message)s"))
    audit = logging.getLogger(AUDIT_LOGGER_NAME)
    audit.setLevel(logging.INFO)
    audit.addHandler(handler)
    audit.propagate = False
    log_file = os.environ.get("HARBOR_MCP_AUDIT_LOG")
    if log_file:
        file_handler = logging.FileHandler(log_file, encoding="utf-8")
        file_handler.setFormatter(logging.Formatter("%(message)s"))
        audit.addHandler(file_handler)


def _token_from(env_name: str) -> str | None:
    """The value of `env_name`, or the SSM SecureString named by `<env_name>_SSM_PARAM` (used on AWS)."""
    value = os.environ.get(env_name)
    if value:
        return value
    param = os.environ.get(f"{env_name}_SSM_PARAM")
    if param:
        import boto3

        ssm = boto3.client("ssm")
        return ssm.get_parameter(Name=param, WithDecryption=True)["Parameter"]["Value"]
    return None


def load_token() -> str:
    """The WRITE token: HARBOR_MCP_TOKEN, or the SSM SecureString named by HARBOR_MCP_TOKEN_SSM_PARAM (used on AWS)."""
    token = _token_from("HARBOR_MCP_TOKEN")
    if token:
        return token
    sys.exit("Set HARBOR_MCP_TOKEN or HARBOR_MCP_TOKEN_SSM_PARAM. Refusing to start without auth.")


def load_read_token() -> str | None:
    """The optional READ-ONLY token: HARBOR_MCP_READ_TOKEN or HARBOR_MCP_READ_TOKEN_SSM_PARAM. None if neither is set."""
    return _token_from("HARBOR_MCP_READ_TOKEN")


def load_store() -> HarborStore:
    """HARBOR_STORE=memory (default) uses the bundled sample data; dynamodb uses HARBOR_DDB_TABLE."""
    kind = os.environ.get("HARBOR_STORE", "memory")
    if kind == "memory":
        data_path = os.environ.get("HARBOR_MCP_DATA")
        return HarborStore.from_file(data_path) if data_path else HarborStore.from_file()
    if kind == "dynamodb":
        from harbor_mcp.dynamo import DynamoBackend

        table = os.environ.get("HARBOR_DDB_TABLE")
        if not table:
            sys.exit("HARBOR_STORE=dynamodb needs HARBOR_DDB_TABLE")
        return HarborStore(DynamoBackend(table))
    sys.exit(f"Unknown HARBOR_STORE {kind!r}; use memory or dynamodb")


def main() -> None:
    import uvicorn

    token = load_token()
    read_token = load_read_token()
    host = os.environ.get("HARBOR_MCP_HOST", "127.0.0.1")
    port = int(os.environ.get("HARBOR_MCP_PORT", "8000"))
    store = load_store()

    configure_logging()
    install_secret_scrubbing((token, read_token or ""))
    app = build_app(
        store, token=token, read_token=read_token, host=host, port=port, public_url=os.environ.get("HARBOR_MCP_PUBLIC_URL")
    )
    uvicorn.run(app, host=host, port=port, log_level="info")


if __name__ == "__main__":
    main()
