"""Harbor Supply MCP server (FICTIONAL client, sample data only).

Six read tools and one write tool over Streamable HTTP, behind a bearer token,
with every tool call written to the audit log.

Run locally:
    HARBOR_MCP_TOKEN=... uv run harbor-mcp
"""

from __future__ import annotations

import logging
import os
import sys
from typing import Any

from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp_types import ToolAnnotations
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse

from harbor_mcp.audit import AUDIT_LOGGER_NAME, ToolCallAuditMiddleware
from harbor_mcp.auth import StaticTokenVerifier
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


def build_server(
    store: HarborStore,
    *,
    token: str | None,
    public_url: str = "http://127.0.0.1:8000",
) -> MCPServer:
    """Build the server. `token=None` turns auth off; only tests do that, in-process."""
    auth_kwargs: dict[str, Any] = {}
    if token is not None:
        auth_kwargs = {
            "token_verifier": StaticTokenVerifier(token),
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
        middleware=[ToolCallAuditMiddleware()],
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
    host: str = "127.0.0.1",
    port: int = 8000,
    public_url: str | None = None,
) -> Starlette:
    """The ASGI app: Streamable HTTP at /mcp, stateless so it can run on Lambda or several replicas."""
    url = public_url or f"http://{host}:{port}"
    mcp = build_server(store, token=token, public_url=url)
    return mcp.streamable_http_app(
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


def load_token() -> str:
    """HARBOR_MCP_TOKEN, or the SSM SecureString named by HARBOR_MCP_TOKEN_SSM_PARAM (used on AWS)."""
    token = os.environ.get("HARBOR_MCP_TOKEN")
    if token:
        return token
    param = os.environ.get("HARBOR_MCP_TOKEN_SSM_PARAM")
    if param:
        import boto3

        ssm = boto3.client("ssm")
        return ssm.get_parameter(Name=param, WithDecryption=True)["Parameter"]["Value"]
    sys.exit("Set HARBOR_MCP_TOKEN or HARBOR_MCP_TOKEN_SSM_PARAM. Refusing to start without auth.")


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
    host = os.environ.get("HARBOR_MCP_HOST", "127.0.0.1")
    port = int(os.environ.get("HARBOR_MCP_PORT", "8000"))
    store = load_store()

    configure_logging()
    app = build_app(store, token=token, host=host, port=port, public_url=os.environ.get("HARBOR_MCP_PUBLIC_URL"))
    uvicorn.run(app, host=host, port=port, log_level="info")


if __name__ == "__main__":
    main()
