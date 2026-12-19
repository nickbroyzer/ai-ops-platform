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

## 2026-12-18 · Session 2 · Step 2: Docker + AWS + GitHub Actions (part 1)

- Synced to the rewritten `origin/main` (commits now use Nick's GitHub no-reply email).
- Cost check sent to Nick; he OK'd it (expected $0 on the AWS Free plan; private-repo Actions within 2,000 free minutes).
- CLI access: IAM user `nick-admin` (created by Nick, passkey MFA, no access keys) + `aws login`
  (short-term credentials). First attempt signed in as root because the browser was on root; those
  credentials were discarded unused (`aws logout`). Second attempt: `aws sts get-caller-identity` →
  `arn:aws:iam::392824859896:user/nick-admin`.
- Installed AWS CLI 2.44.5 and Terraform 1.17.3 (Homebrew).
- Store refactor: business rules in `HarborStore`, data access through a memory or DynamoDB backend.
  All store, tool and HTTP tests now run on both backends (DynamoDB via moto in-process).
  Added SSM token loading and backend selection by env.
- Tests: `uv run pytest -q` → `51 passed in 4.63s`.
- Added `Dockerfile` (python:3.14-slim, uv 0.14.0, Lambda Web Adapter 1.1.0, non-root). Not built locally:
  Docker is not installed on the Mac; CI builds and smoke-tests it.
- Terraform `infra/bootstrap` applied from the Mac: `Apply complete! Resources: 11 added` (state bucket,
  ECR `harbor-mcp`, GitHub OIDC provider, deploy role, $1 monthly budget alert with actual and forecast
  emails). State migrated to `s3://harbor-supply-tfstate-392824859896/bootstrap/`; re-plan → `No changes`.
- Terraform `infra/aws` and `.github/workflows/ci-deploy.yml` written; `terraform validate` → valid.
  Live deploy result: [UNKNOWN] until the first CI run finishes.
