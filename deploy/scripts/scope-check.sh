#!/usr/bin/env bash
# Live least-privilege check against a deployed MCP endpoint (AWS, Azure, or a local port-forward).
# The read token must read but be refused when it tries to create a ticket; the write token must be able to create one;
# a missing or made-up token gets 401. Tokens come from the environment, never from arguments.
#   READ_TOKEN=... WRITE_TOKEN=... scope-check.sh https://host/mcp
set -euo pipefail
URL="${1:?mcp url}"
: "${READ_TOKEN:?set READ_TOKEN}" "${WRITE_TOKEN:?set WRITE_TOKEN}"
H=(-H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' -H 'MCP-Protocol-Version: 2025-06-18')
RETRY=(--max-time 90 --retry 5 --retry-all-errors --retry-delay 5)  # the first request may wait for a cold start

rpc() { # token, json body
  curl -fsS "${RETRY[@]}" -X POST "$URL" "${H[@]}" -H "Authorization: Bearer $1" -d "$2"
}
call() { # token, tool, arguments json
  rpc "$1" "{\"jsonrpc\":\"2.0\",\"id\":1,\"method\":\"tools/call\",\"params\":{\"name\":\"$2\",\"arguments\":$3}}"
}
status() { # token or "" ; prints the HTTP status of tools/list
  local auth=(); [ -n "$1" ] && auth=(-H "Authorization: Bearer $1")
  curl -s "${RETRY[@]}" -o /dev/null -w '%{http_code}' -X POST "$URL" "${H[@]}" ${auth[@]+"${auth[@]}"} -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}'
}
ticket_count() { call "$READ_TOKEN" list_support_tickets '{"status":null}' | jq -r '.result.structuredContent.count'; }
fail() { echo "SCOPE CHECK FAILED: $*"; exit 1; }

echo "== no token / made-up token"
[ "$(status "")" = "401" ] || fail "no token was not refused with 401"
[ "$(status "made-up-token-0000000000000000000000000")" = "401" ] || fail "made-up token was not refused with 401"
echo "both HTTP 401"

echo "== read token reads"
call "$READ_TOKEN" get_order '{"order_id":"SO-50004"}' | tee /tmp/scope-read.json >/dev/null
[ "$(jq -r '.result.isError' /tmp/scope-read.json)" = "false" ] || fail "read token could not read"
jq -e '.result.structuredContent.total == 2758' /tmp/scope-read.json >/dev/null || fail "unexpected order total"
echo "get_order SO-50004 total 2758 with the read token"

echo "== read token must NOT create a ticket"
BEFORE="$(ticket_count)"
call "$READ_TOKEN" create_support_ticket '{"idempotency_key":"scope-check-readonly-0001","customer_id":"C-1001","subject":"must never exist: created by the read token"}' | tee /tmp/scope-deny.json
[ "$(jq -r '.result.isError' /tmp/scope-deny.json)" = "true" ] || fail "read token was NOT refused"
jq -r '.result.content[0].text' /tmp/scope-deny.json | grep -qi "read-only" || fail "refusal did not say read-only"
[ "$(ticket_count)" = "$BEFORE" ] || fail "ticket count changed after the read-token attempt"
echo "refused, ticket count unchanged at $BEFORE"

echo "== write token creates a ticket (fixed idempotency key, so reruns create nothing new)"
call "$WRITE_TOKEN" create_support_ticket '{"idempotency_key":"scope-check-write-0001","customer_id":"C-1001","subject":"Scope check (automated test ticket, fictional)"}' | tee /tmp/scope-write.json
[ "$(jq -r '.result.isError' /tmp/scope-write.json)" = "false" ] || fail "write token could not create a ticket"
echo "created: $(jq -r '.result.structuredContent.created' /tmp/scope-write.json) ticket: $(jq -r '.result.structuredContent.ticket.ticket_id' /tmp/scope-write.json)"
call "$READ_TOKEN" list_support_tickets '{"status":null}' | jq -e '.result.structuredContent.tickets | map(.subject) | index("Scope check (automated test ticket, fictional)") != null' >/dev/null \
  || fail "the ticket made with the write token is not visible to the read token"
echo "SCOPE CHECK PASSED"
