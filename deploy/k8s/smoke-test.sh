#!/usr/bin/env bash
# Smoke test for the Helm release: health check, 401 without a token, tools/list and one tool call, all
# through the cluster Service (kubectl port-forward). Usage: smoke-test.sh <release> <namespace> <secret> [secret-key]
set -euo pipefail
REL="${1:?release}"; NS="${2:?namespace}"; SECRET="${3:?secret}"; KEY="${4:-token}"
PORT="${LOCAL_PORT:-18080}"
READ_KEY="${5:-read-token}"

TOKEN="$(kubectl -n "$NS" get secret "$SECRET" -o "jsonpath={.data.$KEY}" | base64 -d)"
echo "::add-mask::$TOKEN"

kubectl -n "$NS" port-forward "svc/$REL" "$PORT:80" >/tmp/port-forward.log 2>&1 &
PF=$!
trap 'kill $PF 2>/dev/null || true' EXIT
for _ in $(seq 1 30); do curl -fsS "http://127.0.0.1:$PORT/healthz" >/dev/null 2>&1 && break; sleep 1; done

URL="http://127.0.0.1:$PORT"
H=(-H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' -H 'MCP-Protocol-Version: 2025-06-18')

echo "== GET /healthz"
curl -fsS "$URL/healthz" | tee /tmp/health.json; echo
grep -q '"status":"ok"' /tmp/health.json || grep -q '"status": "ok"' /tmp/health.json

echo "== POST /mcp tools/list without token (expect 401)"
code=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$URL/mcp" "${H[@]}" -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}')
echo "HTTP $code"; test "$code" = "401"

echo "== POST /mcp tools/list with token"
curl -fsS -X POST "$URL/mcp" "${H[@]}" -H "Authorization: Bearer $TOKEN" \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}' | tee /tmp/tools.json; echo
for t in get_order list_orders check_inventory list_support_tickets create_support_ticket; do
  grep -q "\"name\":\"$t\"" /tmp/tools.json || { echo "missing tool $t"; exit 1; }
done

echo "== tools/call check_inventory HS-BOLT-38"
curl -fsS -X POST "$URL/mcp" "${H[@]}" -H "Authorization: Bearer $TOKEN" \
  -d '{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"check_inventory","arguments":{"sku":"HS-BOLT-38"}}}' | tee /tmp/call.json; echo
grep -q '"backordered_qty":125' /tmp/call.json
# Least privilege: when the Secret also holds a read-only token, prove it can read but cannot create a ticket.
READ_B64="$(kubectl -n "$NS" get secret "$SECRET" -o "jsonpath={.data.$READ_KEY}" 2>/dev/null || true)"
if [ -n "$READ_B64" ]; then
  READ_TOKEN="$(echo "$READ_B64" | base64 -d)"; echo "::add-mask::$READ_TOKEN"
  echo "== least-privilege check"
  READ_TOKEN="$READ_TOKEN" WRITE_TOKEN="$TOKEN" "$(dirname "$0")/../scripts/scope-check.sh" "$URL/mcp"
fi
echo "SMOKE TEST PASSED"
