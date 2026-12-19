# Build plan

Source of truth for scope: AI-OPS-PLATFORM-BRIEF.md (project brief). One part at a time; each part passes
its tests before the next starts. Nothing that costs money without Nick's OK and a stated cost.

| # | Part | Status |
|---|---|---|
| 1 | Repo + MCP server running locally with tests | **Done** (2026-12-18): 24 tests pass locally |
| 2 | Docker + AWS (Terraform, Lambda container + Function URL, DynamoDB, token in SSM) + GitHub Actions deploy with OIDC | **Done** (2026-12-19): CI run 50446573547 green (test, image, deploy); live endpoint checked from the Mac |
| 3 | Helm chart, installed on kind in CI with a smoke test | **Done** (2026-12-19): CI run 50447792397 green (test, helm-kind, image, deploy) |
| 4 | Azure Container Apps (Terraform) | **Done** (2026-12-19): CI run 50452620132 green (test, helm-kind, image, deploy, deploy-azure); live endpoint checked from the Mac |
| 5 | Data pipeline: load messy orders, invoices, tickets; clean; load into the store | **Done** (2026-12-19): CI run 50455632869 green (test, helm-kind, image, deploy, deploy-azure); live DynamoDB load and live MCP read-back checked |
| 6 | LangGraph agent over the MCP tools (actions wait for approval) + evals in CI | **Done** (2026-12-19): CI green; mocked evals 29/29 in CI; live run on Claude Sonnet 5.5: 26/29 first scored, 29/29 on rerun after fixing 3 over-strict answer rules (see session log) |
| 7 | Security: prompt-injection eval suite in CI, read-only vs write token scopes, rate limiting, dependency and image scans in CI, `docs/THREAT-MODEL.md` | **Done** (2026-12-19): CI run 50461988596 green; injection suite 27/27 blocked mocked (baseline 14/27) and 27/27 live on Sonnet 5.5; read/write tokens, rate limit and scans live on AWS and Azure; see session log and `docs/THREAT-MODEL.md`. Cleanup 2026-12-19: image base now Alpine (196 -> 9 findings, High/Critical 63 -> 0); golden set 29/29 live on Sonnet 5.5 after hardening |
| 8 | README with architecture diagram, demo video, link from the evidence repo | **README + demo + public-readiness scan done** (2026-12-19), waiting for Nick's review; repo still private; evidence-repo link not done (other repo) |
| 9 | Resume, LinkedIn and Earpiece answers, drafted from real results only | Not started |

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

## Step 5 scope

- `harbor-pipeline generate`: messy fake source files (`data/raw/`): duplicates, missing fields, mixed date formats, bad
  ids, totals that do not match line items, unreadable rows. Every planted defect is counted in `EXPECTED.json`.
- `harbor-pipeline run`: extract, repair (one function per rule), schema check (pydantic), reference checks, reject with a
  reason to `rejects.jsonl`, idempotent load, run report (rows in, cleaned, rejected by reason, loaded, already there).
- Targets: in-memory store locally, DynamoDB table on AWS (the one the Lambda MCP server reads).
- Tests: unit tests for each cleaning rule, report vs planted defects, a second run loads zero and changes nothing,
  existing records never overwritten, MCP tools return the loaded data. Both store backends (memory and DynamoDB via moto).
- CI: tests; a two-run pipeline step on the in-memory store; a two-run load into the live table, then a live MCP call.

## Step 7 scope (Security; planned, not started)

Added 2026-12-19 (see D24). Starts only after steps 5 and 6 are done, because it tests the step 6 agent.

- **Prompt-injection eval suite** against the step 6 agent: poisoned support-ticket text, crafted user questions and
  tool output that try to make the agent call tools it should not, leak the token or skip approval. Every case must be
  blocked. The suite runs in CI and fails the build if any case gets through.
- **Least-privilege tool access**: separate read-only and write scopes on the MCP server, so a read token cannot create
  tickets. Tests prove it.
- **Rate limiting** on the MCP endpoint, with a test.
- **CI security scans**: dependency audit and container image vulnerability scan. The build fails on high-severity findings.
- **`docs/THREAT-MODEL.md`**: what is protected, from whom, how, and what is not covered.

Steps 8 (README, demo, evidence-repo link) and 9 (resume, LinkedIn, Earpiece) were steps 7 and 8 before this change.
