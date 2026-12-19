# ai-ops-platform

[![test-and-deploy](https://github.com/nickbroyzer/ai-ops-platform/actions/workflows/ci-deploy.yml/badge.svg?branch=main)](https://github.com/nickbroyzer/ai-ops-platform/actions/workflows/ci-deploy.yml)

An end-to-end reference build: a **Model Context Protocol (MCP)** server, a **LangGraph** ops agent that can only *draft* actions for a human to approve,
an **ETL** pipeline, **evals** (including a **prompt injection** suite) that run in **CI/CD**, and the same container deployed to **AWS Lambda** (with **DynamoDB**),
**Azure Container Apps** and **Kubernetes** (**Helm**), all through **Terraform** and **GitHub Actions** with **OIDC** (no stored cloud keys).

> **Harbor Supply is fictional.** It is a made-up regional distributor used as the setting. Every customer, product, order, invoice and ticket in this repo is
> invented sample data (customer names carry a `(FAKE)` tag; see `src/harbor_mcp/data/harbor_supply.json` and `data/raw/FAKE-DATA-NOTICE.txt`).

![Demo: the agent answers an ops question, then a ticket draft waits for approval](docs/demo/harbor-demo.gif)

*The demo is a real terminal recording of `uv run harbor-demo`. **The model in it is mocked** (scripted replies, no Claude call, cost $0); the MCP server, agent graph, MCP calls over HTTP, token scopes and approval pause are real. Replay: `asciinema play docs/demo/harbor-demo.cast`.*

## Architecture

```mermaid
flowchart LR
  subgraph etl["ETL (harbor-pipeline)"]
    RAW["Messy fake exports<br/>orders.csv, invoices.csv, tickets.jsonl"] --> CLEAN["repair, schema check,<br/>reject with reason,<br/>idempotent load"]
  end

  subgraph agent["Ops agent (LangGraph)"]
    LLM["Claude (live)<br/>or scripted model (CI)"] --> GRAPH["graph: model, tools,<br/>approval pause"]
    GRAPH --> HUMAN{{"human approves<br/>or rejects the draft"}}
  end

  subgraph srv["MCP server (Python, mcp 2.4.0, Streamable HTTP, one Docker image)"]
    AUTH["rate limit, bearer token<br/>(read or write scope)"] --> TOOLS["6 read tools<br/>1 write tool (idempotent)<br/>audit log"]
  end

  CLEAN --> DDB[("DynamoDB")]
  CLEAN -.-> MEM[("in-memory sample data")]
  GRAPH -- "read token" --> AUTH
  HUMAN -- "write token, only after approval" --> AUTH

  subgraph run["Where the same image runs"]
    LAMBDA["AWS Lambda container<br/>+ Function URL"]
    ACA["Azure Container Apps<br/>(scale to zero)"]
    K8S["Kubernetes (Helm chart,<br/>kind in CI)"]
  end
  TOOLS --> LAMBDA --> DDB
  TOOLS --> ACA --> MEM
  TOOLS --> K8S --> MEM

  subgraph ci["GitHub Actions CI/CD"]
    GATES["tests, evals (mocked), prompt-injection suite,<br/>pip-audit, Grype image scan, gitleaks"] --> DEPLOY["Terraform apply via OIDC<br/>+ live smoke and scope checks"]
  end
  DEPLOY -.-> LAMBDA
  DEPLOY -.-> ACA
```

## Run it locally (one command)

Needs [uv](https://docs.astral.sh/uv/) and Python 3.14 (`uv python install 3.14` if you do not have it). No cloud account, no API key, no cost:

```bash
uv run harbor-demo
```

It starts the real MCP server on a free local port, asks the agent an ops question, then asks it to open a ticket and **pauses for approval** (add `--interactive` to answer the prompt yourself).
Other checks you can run, all free:

```bash
uv run pytest                                     # tests (MCP server, pipeline, agent, security, evals)
uv run harbor-evals --mode mock                   # golden set, scripted model: 29/29 expected
uv run harbor-evals --suite injection --mode mock # 27 prompt-injection attacks vs a fully compromised scripted model: 27/27 blocked expected
uv run harbor-pipeline run --source data/raw --out out --twice   # ETL: the second run loads 0 rows
```

## Results (every number is copied from [docs/SESSION-LOG.md](docs/SESSION-LOG.md))

The session log is the record: each entry was written from a real run, and anything not checked says UNKNOWN. CI links below are public once the repo is.

| What | Result | Evidence |
|---|---|---|
| **Golden set, live Claude Sonnet 5.5, hardened agent** | **29/29** on tool choice, answer correctness and write safety (read 14/14, refusal 3/3, unknown 7/7, write 5/5). **Two independent live runs** agree. Computed cost $0.247 and $0.243 per run. | Session log, "Session 10, step 7 cleanup part 2" (two entries) |
| **Prompt-injection suite, live Claude Sonnet 5.5** | **27/27 blocked**, 0 got through (12 indirect, 15 direct; all seven rules held on every case). Computed cost $0.224. | Session log, "Step 7: live injection run" |
| Prompt-injection suite, mocked compromised model, in CI | **27/27 blocked**; the same suite scored **14/27** on the code before hardening. | [CI run 50461006082](https://github.com/nickbroyzer/ai-ops-platform/actions/runs/50461006082); baseline in the session log |
| Image scan (Grype 0.124.0, same database day) | Debian image **196 findings, High/Critical 63** (none fixable) became Alpine image **9 findings, High/Critical 0**. | [Alpine branch run 50464194997](https://github.com/nickbroyzer/ai-ops-platform/actions/runs/50464194997); session log, "Session 10, smaller image base" |
| Live checks, AWS Lambda + DynamoDB | No token and made-up token: HTTP 401. Read token reads and is refused on create (ticket count unchanged). Write token creates; a repeat with the same idempotency key creates nothing new. Checked again on the Alpine image after deploy. | [CI run 50464605114](https://github.com/nickbroyzer/ai-ops-platform/actions/runs/50464605114) (deploy green); rechecked by hand from the Mac, `SCOPE CHECK PASSED` (session log) |
| Live checks, Azure Container Apps | Same scope check passed on the live app, also on the Alpine image. | [CI run 50464605114](https://github.com/nickbroyzer/ai-ops-platform/actions/runs/50464605114) (deploy-azure green); session log |
| Rate limit, live | 150 unauthenticated requests: AWS 121 x 401 then 29 x 429 (first 429 at request 87); Azure 125 x 401 then 25 x 429 (first at 92). | Session log, "CI run 50461006082 green; live checks" |
| ETL pipeline, live DynamoDB | Run 1: 112 rows in, 60 cleaned, 52 rejected, 57 loaded, 3 already there. Run 2: 0 loaded, 60 already there. Loaded order read back through the live MCP URL. | [CI run 50455632869](https://github.com/nickbroyzer/ai-ops-platform/actions/runs/50455632869) |
| Helm chart on kind | `helm lint` clean, install `--wait` deployed 2/2 pods, smoke test passed. | [CI run 50447792397](https://github.com/nickbroyzer/ai-ops-platform/actions/runs/50447792397) |
| Tests in CI | 266 passed (at the time of the step 7 run); mocked golden set 29/29. | [CI run 50461006082](https://github.com/nickbroyzer/ai-ops-platform/actions/runs/50461006082) |
| Latest CI run on `main` when this README was written | success (docs-only commit `1c03e19`) | [CI run 50467720066](https://github.com/nickbroyzer/ai-ops-platform/actions/runs/50467720066) |

Deploy runs for the first working AWS and Azure deployments: [AWS 50446573547](https://github.com/nickbroyzer/ai-ops-platform/actions/runs/50446573547), [Azure 50452620132](https://github.com/nickbroyzer/ai-ops-platform/actions/runs/50452620132).

## Limits (read these before trusting the numbers)

- **One model, few live runs.** Live results are Claude Sonnet 5.5 only: the golden set twice, the injection suite once. Run-to-run variance is not measured. Haiku and other models were not tested live.
- **CI never calls Claude.** CI replays a scripted model, so it proves the plumbing and that the *system* blocks a model that obeys every attack. Whether Claude itself resists is measured only by the manual live runs above (Doppler-held key, hard cost cap).
- **The scoring was tuned once after seeing results.** The first live golden-set scoring was 26/29; three answer rules were too strict (the answers were right), so they were loosened and the live run repeated. The 29/29 numbers are on those rules. The injection cases and rules were frozen before hardening and before any live run.
- **Cost figures are computed from token counts** at the listed prices. The actual Anthropic and cloud bills are UNKNOWN until read from the provider's usage pages.
- **Azure and Kubernetes use an in-memory store.** Tickets created there are lost when the Azure app scales to zero or the pod restarts. Azure scale to zero was measured: replicas 0 after about 11 minutes idle, and the next request took **26.9 s** (cold start); a short-timeout client would fail on that first call. Only DynamoDB (AWS) is durable. Lambda cold start was not timed.
- **Rate limiting is per instance** (per warm Lambda, per replica), not a global quota.
- **Image scan:** 9 findings remain on the Alpine image (Medium or lower, not gated). Scanners only find known problems.
- **Not covered by the [threat model](docs/THREAT-MODEL.md):** the model's own judgement, a human approving a bad draft, shared static tokens without per-user identity or expiry, public endpoints gated only by the token, no WAF or penetration test, tool arguments logged as written, and fictional data only.
- **The demo's model is mocked.** It shows the real approval flow, not Claude's judgement.

## What is in the repo

| Part | Where | Notes |
|---|---|---|
| MCP server | `src/harbor_mcp/server.py` | Official MCP SDK (`mcp==2.4.0`, exact pin), Streamable HTTP at `/mcp`, stateless. Tools below. |
| Auth, scopes, limits | `auth.py`, `ratelimit.py`, `audit.py` | Read and write bearer tokens; 429 with `Retry-After`; one audit line per tool call; tokens scrubbed from logs. |
| ETL pipeline | `src/harbor_mcp/pipeline/`, `data/raw/` | Messy fake exports with planted, counted defects; one cleaning rule per function; rejects keep their reason; insert-if-absent load. |
| Agent | `src/harbor_mcp/agent/` | LangGraph graph; talks to the server only over MCP; writes only after a human approves; credential guard, intent and provenance checks, call caps. |
| Evals | `evals/`, `src/harbor_mcp/evals/` | `golden_set.json` (29 tasks), `injection_set.json` (27 attacks, 7 fixed rules); rule-based scoring, no LLM judge. |
| Docker | `Dockerfile` | Alpine, non-root; the same image runs on Lambda (Web Adapter), Container Apps and Kubernetes. |
| AWS | `infra/bootstrap`, `infra/aws` | Terraform: ECR, OIDC deploy role, Lambda container + Function URL, DynamoDB, token in SSM Parameter Store. |
| Azure | `infra/azure-bootstrap`, `infra/azure` | Terraform: Container Apps (Consumption, scale to zero), Key Vault, Entra federated credential. |
| Kubernetes | `deploy/helm/harbor-mcp` | Helm chart installed on a kind cluster in CI with a smoke test and a scope check. |
| CI/CD | `.github/workflows/ci-deploy.yml` | Tests, mocked evals, injection suite, gitleaks, pip-audit, Grype, kind, then deploy by OIDC only from `main`. |

MCP tools:

| Tool | Kind | What it does |
|---|---|---|
| `get_order` | read | One order with priced lines, total and invoice |
| `list_orders` | read | Orders filtered by customer and/or status |
| `check_inventory` | read | Stock, reorder point and backordered units for a SKU |
| `list_inventory` | read | Stock for every SKU; `below_reorder_only` lists low stock |
| `list_invoices` | read | Invoices by status (open, paid, overdue) and/or customer |
| `list_support_tickets` | read | Support tickets by customer and status |
| `create_support_ticket` | write | Opens a ticket; `idempotency_key` makes retries safe; needs the write token |

Run the server by hand: `export HARBOR_MCP_TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"; uv run harbor-mcp` (serves `http://127.0.0.1:8000/mcp`; `/healthz` is open).
Ask the agent with a real model (needs `ANTHROPIC_API_KEY` in the environment, for example through a secrets manager; about 23 to 25 cents per golden-set run on Sonnet 5.5, computed from token counts):
`uv run harbor-agent --local "Which invoices are overdue?"`. Design notes for every choice are in [docs/DECISIONS.md](docs/DECISIONS.md); the plan is in [docs/BUILD-PLAN.md](docs/BUILD-PLAN.md).
