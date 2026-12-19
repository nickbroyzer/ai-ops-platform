# Build plan

Source of truth for scope: AI-OPS-PLATFORM-BRIEF.md (project brief). One part at a time; each part passes
its tests before the next starts. Nothing that costs money without Nick's OK and a stated cost.

| # | Part | Status |
|---|---|---|
| 1 | Repo + MCP server running locally with tests | **Done** (2026-12-18): 24 tests pass locally |
| 2 | Docker + AWS (Terraform, Lambda container + Function URL, DynamoDB, token in SSM) + GitHub Actions deploy with OIDC | **Done** (2026-12-19): CI run 50446573547 green (test, image, deploy); live endpoint checked from the Mac |
| 3 | Helm chart, installed on kind in CI with a smoke test | **Done** (2026-12-19): CI run 50447792397 green (test, helm-kind, image, deploy) |
| 4 | Azure Container Apps (Terraform) | **Done** (2026-12-19): CI run 50452620132 green (test, helm-kind, image, deploy, deploy-azure); live endpoint checked from the Mac |
| 5 | Data pipeline: load messy orders, invoices, tickets; clean; load into the store | Not started |
| 6 | LangGraph agent over the MCP tools (actions wait for approval) + evals in CI | Not started |
| 7 | README with architecture diagram, demo video, link from the evidence repo | Not started |
| 8 | Resume, LinkedIn and Earpiece answers, drafted from real results only | Not started |

## Step 1 scope (done)

- Python 3.14 project managed by uv; `mcp==2.4.0` pinned exactly; lockfile committed
- Fictional sample data in `src/harbor_mcp/data/harbor_supply.json`, labeled fake in the file and the README
- Four read tools: `get_order`, `list_orders`, `check_inventory`, `list_support_tickets`
- One write tool: `create_support_ticket` with an idempotency key
- Streamable HTTP at `/mcp`, stateless, JSON responses
- Static bearer-token auth through the SDK's `TokenVerifier`
- Audit log line for every tool call
- Tests: store unit tests, tools through the SDK client in-process, and the real server over HTTP

## Not done in step 1 (on purpose)

- No GitHub repo, no push, no CI yet (Nick's instruction for this session)
- No Docker image (step 2)
- Data lives in memory; the idempotency record is lost on restart (DynamoDB in step 2 fixes this)
