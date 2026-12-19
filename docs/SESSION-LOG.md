# Session log

Every commit adds an entry. Results are quoted from real runs; anything not checked is marked [UNKNOWN].

## 2026-12-18 · Session 1 · Step 1: MCP server

- Read the project brief. Created `~/Projects/ai-ops-platform` (git, uv, Python 3.14).
- Built the Harbor Supply MCP server on `mcp==2.4.0`: 4 read tools, 1 write tool with idempotency key,
  static bearer-token auth, audit log line per tool call, Streamable HTTP at `/mcp`, open `/healthz`.
- Added fictional sample data, labeled fake.
- Tests: `uv run pytest -q` → `24 passed in 1.18s`; verbose rerun before commit: `24 passed in 1.29s`.
- Manual check, server started with `uv run harbor-mcp` on a free local port:
  `/healthz` → `{"status":"ok"}`; POST `/mcp` without token → `401`; `tools/call check_inventory HS-LAMP-LED`
  with token → `on_hand 17, below_reorder_point true, backordered_qty 12`; the audit line showed
  `client_id harbor-ops-client, outcome ok`.
- Not done: no GitHub repo, no push, no CI (by instruction). Nothing was spent.
- Next: step 2 (Docker + AWS + GitHub Actions), after Nick's go and a cost check.

## 2026-12-18 · Session 1 · Private GitHub repo

- Created `github.com/nickbroyzer/ai-ops-platform` as **private** (Nick's instruction: stays private until he approves public).
- Secret scan before push: `gitleaks 8.30.1` over git history (`1 commits scanned … no leaks found`) and the
  working tree (`no leaks found`); a pattern grep for AWS, Anthropic, GitHub, Slack, Google keys and private keys found nothing.
- Added a local `.git/hooks/pre-push` hook that runs gitleaks and blocks the push on any finding
  (hooks are not committed; re-create it on a new clone).
- Pushed `main`.
