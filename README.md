# ai-ops-platform

A reference AI ops platform for **Harbor Supply**, a regional distributor.

> **Harbor Supply is fictional.** Every customer, product, order, invoice and ticket in this repo is
> made-up sample data (`src/harbor_mcp/data/harbor_supply.json`). Customer names carry a `(FAKE)` tag.

Status: steps 1-5 built (MCP server, AWS, Kubernetes, Azure, data pipeline); step 6 (agent + evals) built. See [docs/BUILD-PLAN.md](docs/BUILD-PLAN.md).

## MCP server (step 1)

A Model Context Protocol (MCP) server in Python on the official MCP SDK (`mcp==2.4.0`, pinned),
served over Streamable HTTP at `/mcp`.

| Tool | Kind | What it does |
|---|---|---|
| `get_order` | read | One order with priced lines, total and invoice |
| `list_orders` | read | Orders filtered by customer and/or status |
| `check_inventory` | read | Stock, reorder point and backordered units for a SKU |
| `list_inventory` | read | Stock for every SKU; `below_reorder_only` lists low stock |
| `list_invoices` | read | Invoices by status (open, paid, overdue) and/or customer |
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

## Data pipeline (step 5)

Cleans messy Harbor Supply exports (fictional) and loads them into the same store the MCP server reads.

```bash
uv run harbor-pipeline generate --out data/raw           # messy fake files (committed in data/raw)
uv run harbor-pipeline run --source data/raw --out out --twice
```

Prints a run report (rows in, cleaned, rejected by reason, loaded, already there) and writes `out/rejects.jsonl` (each
rejected row with its reason) and `out/run-report.json`. `--twice` runs it again in the same process: the second run loads
0 rows. `--target dynamodb --table <name>` loads into DynamoDB; `--export-data FILE` writes the in-memory result so
`HARBOR_MCP_DATA=FILE uv run harbor-mcp` serves it. Design notes: D25-D28 in [docs/DECISIONS.md](docs/DECISIONS.md).

## Ops agent and evals (step 6)

A LangGraph agent answers ops questions (overdue invoices, low stock, open tickets) by calling the MCP server's tools over
MCP. It cannot write on its own: opening a ticket is a *draft* that waits for a human to approve it. Design: D30-D32.

```bash
# needs ANTHROPIC_API_KEY in the environment (for example `doppler run -- ...`); the key is never printed
uv run harbor-agent --local "Which invoices are overdue?"          # starts a local MCP server on the sample data
HARBOR_MCP_URL=https://.../mcp HARBOR_MCP_TOKEN=... uv run harbor-agent "Open a ticket for C-1004 about SO-50004"
```

Evals: `evals/golden_set.json` has 29 tasks (reads, "I don't know", refusals, writes). Each is scored on tool choice, answer
correctness and write safety.

```bash
uv run harbor-evals --mode mock    # free: scripted model, real MCP server over HTTP; runs in CI and must be 100%
uv run harbor-evals --mode live    # real Claude; costs API money (about 23 cents on Sonnet 5.5, about 2 cents on the default Haiku); needs the key
```

The mocked run checks the plumbing and the scorers, not Claude's judgement; the live run is the measure of the model. Real
results are recorded in [docs/SESSION-LOG.md](docs/SESSION-LOG.md).
