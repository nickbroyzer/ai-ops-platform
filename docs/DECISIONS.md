# Decisions

Newest at the bottom. Each entry: what, why, and what would change it.

## D1. MCP SDK pinned to mcp==2.4.0 (2026-12-18)
Latest release on PyPI on the day of the build. v2 renamed `FastMCP` to `MCPServer`, so all code uses
`mcp.server.mcpserver.MCPServer`. Exact pin so CI and the cloud images run the same SDK as local tests.

## D2. Python 3.14 via uv (2026-12-18)
Already installed on the Mac, newest stable. 3.15 is installed too but is too new for some wheels.
Revisit in step 2 if the Lambda base image needs a different version.

## D3. Stateless Streamable HTTP with JSON responses (2026-12-18)
`stateless_http=True, json_response=True`. No server-side session, so the same container works on
Lambda (step 2), several Kubernetes replicas (step 3) and Container Apps (step 4) without sticky sessions.
Trade-off: no server-initiated streaming, which none of the five tools needs.

## D4. Static bearer token through the SDK's TokenVerifier (2026-12-18)
One shared token from `HARBOR_MCP_TOKEN` (SSM Parameter Store in AWS later), compared in constant time.
Using the SDK hook means the SDK's own bearer middleware returns 401 before any MCP message runs.
Full OAuth is out of scope for a single-client demo. The server refuses to start without a token,
and a token must be at least 24 characters.

## D5. Audit logging as SDK server middleware (2026-12-18)
`ToolCallAuditMiddleware` wraps every `tools/call`, so failed calls (unknown id, bad input, unknown tool)
are logged as well as successful ones. One JSON line each: ts, request_id, client_id, tool, arguments
(strings over 500 chars truncated), outcome (`ok` / `tool_error` / `protocol_error`), error, duration_ms.
Requests refused by auth never reach MCP, so they appear only in the uvicorn access log as 401.

## D6. Idempotency for the write tool (2026-12-18)
`create_support_ticket` requires an `idempotency_key` (8-128 chars). Same key + same request returns the
original ticket with `created: false`. Same key + different request is refused. Request identity is a
SHA-256 of (customer_id, subject, priority, order_id). Held in memory in step 1; moves to DynamoDB with a
conditional write in step 2.

## D7. Write tool is "open a support ticket" (2026-12-18)
Low-risk, easy to reason about, and a natural action for the step 6 agent to draft and wait for approval on.

## D8. Open /healthz (2026-12-18)
Unauthenticated, returns only `{"status": "ok"}`. Needed for Kubernetes probes and cloud health checks.
