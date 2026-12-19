# ai-ops-platform

A reference AI ops platform for **Harbor Supply**, a regional distributor.

> **Harbor Supply is fictional.** Every customer, product, order, invoice and ticket in this repo is
> made-up sample data (`src/harbor_mcp/data/harbor_supply.json`). Customer names carry a `(FAKE)` tag.

Status: **step 1 of 8 built** (MCP server running locally with tests). See [docs/BUILD-PLAN.md](docs/BUILD-PLAN.md).

## MCP server (step 1)

A Model Context Protocol (MCP) server in Python on the official MCP SDK (`mcp==2.4.0`, pinned),
served over Streamable HTTP at `/mcp`.

| Tool | Kind | What it does |
|---|---|---|
| `get_order` | read | One order with priced lines, total and invoice |
| `list_orders` | read | Orders filtered by customer and/or status |
| `check_inventory` | read | Stock, reorder point and backordered units for a SKU |
| `list_support_tickets` | read | Support tickets by customer and status |
| `create_support_ticket` | write | Opens a ticket; `idempotency_key` makes retries safe |

- **Auth:** every request to `/mcp` needs `Authorization: Bearer <HARBOR_MCP_TOKEN>`; anything else gets 401.
  The server will not start without a token. `/healthz` is open and returns only `{"status": "ok"}`.
- **Audit log:** every tool call writes one JSON line (time, client, tool, arguments, outcome, duration)
  to stderr, and to `HARBOR_MCP_AUDIT_LOG` if set.

### Run it

```bash
uv sync
export HARBOR_MCP_TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
uv run harbor-mcp            # http://127.0.0.1:8000/mcp ; HARBOR_MCP_PORT to change
```

### Test it

```bash
uv run pytest
```

The tests start the real server on a free local port and talk to it over HTTP with the MCP SDK client.
