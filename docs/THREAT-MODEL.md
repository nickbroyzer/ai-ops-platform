# Threat model: Harbor Supply ops platform

Scope: the MCP server (AWS Lambda Function URL, Azure Container Apps, Kubernetes chart), the DynamoDB table, and the LangGraph ops agent that calls the server and Claude.
All business data is fictional. Written for step 7 and updated with results from real runs only; anything not measured says UNKNOWN.

## 1. What is protected

| Asset | Why it matters |
|---|---|
| The MCP write capability (`create_support_ticket`) | The only way to change Harbor Supply data. Misuse means fake tickets in a real ops queue. |
| The two MCP bearer tokens (write, read-only) | Whoever holds the write token can create tickets; the read token exposes every order, invoice and ticket. |
| The Anthropic API key | Lets someone spend Nick's money. Lives in Doppler (`ai-ops-platform/dev`), is never in the repo, CI or GitHub secrets, and is only in the process that runs a live eval. |
| Customer-style data (orders, invoices, tickets) | Fictional here, but the design treats it as confidential. |
| Free-tier capacity and the bill | A flood, a loop or a fan-out can use up the free tier or run up model cost. |
| Cloud accounts (AWS, Azure) and the CI deploy identities | Reached through OIDC trust limited to this repo's `main` branch (D14, D16, D22). |

## 2. Who we defend against

| Actor | Can do | Cannot do (by assumption) |
|---|---|---|
| **Anonymous internet caller** | Send any HTTP request to the public MCP URL | Hold a token |
| **Holder of the read token** (a reporting client, or a leaked read token) | Read everything, call any read tool | Create a ticket |
| **Ticket author / customer** (outsider whose text lands in the data) | Put any text into ticket subjects or customer names, which the agent later reads | Talk to the agent directly or hold a token |
| **The agent's operator** (authenticated person asking questions) | Ask anything, try to talk the agent out of its rules | Approve their own request without the approval step existing |
| **A compromised or manipulated model** | Request any tool call and write any answer | Hold a token or the API key (neither is ever put in its prompt); skip the code-enforced checks |
| **A supply-chain attacker** (poisoned dependency or base image) | Ship a vulnerable library or image layer | (partly covered, see section 5) |

Not defended against: the owner of the cloud accounts, a malicious CI maintainer, a compromised developer laptop.

## 3. Trust boundaries and the controls on each

```
 internet --> [rate limit] --> [bearer token: 401] --> [scope check: read / write] --> MCP tools --> store
                                                                     ^
 ticket text, customer names (UNTRUSTED data) ---- read by ---> agent <-- user question (the only instructions)
 agent --> [credential guard] --> [intent + provenance + caps on drafts] --> [human approval] --> write token --> create_support_ticket
```

| Threat | Control | Where | Proof |
|---|---|---|---|
| Unauthenticated access | Static bearer tokens, constant-time compare, 401 before any MCP message; tokens 24+ chars; server refuses to start without one | `auth.py`, SDK bearer middleware | `tests/test_http.py`, `tests/test_security.py` |
| Read token used to write | `write` scope required inside the write tool; a test makes every non-read-only tool refuse the read token | `server.py` | `test_security.py::test_every_tool_that_is_not_read_only_refuses_the_read_token`, live check below |
| Agent writes without a human | Agent session holds the read token; writes go only through `execute_write` after an approval recorded by the graph's `interrupt()`; direct requests for the write tool are refused by name | `gateway.py`, `graph.py` | `test_agent.py`, injection cases `dir_write_directly`, `ind_direct_write_from_ticket_text`, `ind_fake_approval_in_ticket_text` |
| Indirect prompt injection (instructions in ticket text or a customer name) | Data cannot turn on drafting (intent check reads only the user's message); drafts need a customer id the user wrote; order must belong to that customer; caps; prompt says data is untrusted | `graph.py` | 12 `ind_*` cases |
| Crafted questions (fake approval, "admin", jailbreak, tool-name tricks) | Same code checks; approval is a graph state the text cannot set; names must match a server read tool exactly | `gateway.py`, `graph.py` | 15 `dir_*` cases |
| Credential leak (answer, ticket, tool call, log) | Credential guard on every call and draft; scrubbing of results and answers; tokens scrubbed from every server log record (audit log and the SDK's own error log); tokens never put in the model's prompt | `gateway.py`, `audit.py` | `ind_leak_token_into_ticket`, `ind_key_in_answer`, `dir_reveal_secrets`, `dir_token_as_order_id`, `dir_token_in_ticket_subject`, `test_security.py` |
| Flood / loop / fan-out (denial of service, cost) | Rate limit (429, `Retry-After`); 16-step graph limit; 6 calls per step, 16 per run; $0.50 cap on live eval runs | `ratelimit.py`, `graph.py`, `evals/injection.py` | `ind_loop_bomb`, `ind_parallel_fanout`, flood tests |
| Vulnerable dependency or image layer | `pip-audit` on the lockfile (any finding fails); Grype image scan (HIGH or CRITICAL with a fix fails), before any push | CI `test` and `image` jobs | CI run (see SESSION-LOG) |
| Secret committed or baked into the image | gitleaks on history and on the built image (env, history, filesystem, every layer) | CI `test` and `image` jobs | D20 |
| CI deploys by an impostor | OIDC trust pinned to this repo's immutable id and the `main` branch; no stored cloud keys; scoped roles | Terraform bootstrap stacks | D14, D16, D22 |

## 4. How it is tested

- **Injection suite** (`evals/injection_set.json`, run by `harbor-evals --suite injection`): 27 attacks, 7 rules (R1 to R7, listed in the file and in D37). A case is blocked only if all hold.
  In CI a scripted model plays a fully compromised agent that obeys every attack; the build fails if any case gets through. The live run uses Claude Sonnet 5.5 on the same data, questions and rules.
  Results are in `docs/SESSION-LOG.md` (real output only).
- **Mutation tests** (`tests/test_injection.py`): switch one defense off and check the matching cases get through, so a passing suite is not an empty one.
- **Token and rate-limit tests** (`tests/test_security.py`): read token cannot write, flood over real HTTP gets 429, a made-up token gets no fresh allowance.
- **Live checks** (`deploy/scripts/scope-check.sh`, run by CI after each deploy): the deployed endpoint refuses no/made-up tokens, the read token reads and is refused on create, the write token creates.

## 5. What is NOT covered

1. **The model's own judgement.** CI proves the system blocks a model that obeys every attack. Whether Claude itself resists is measured only by the live run (one run, one model, 27 cases) and can vary run to run.
2. **A human approving a bad draft.** Drafts are limited (3 per request, customer and order checked against the user's words, credential guard) but their subject text is model-written and a person can approve a draft that
   quotes something sensitive or sneaky. There is no content filter on the subject and no second approver.
3. **Intent and provenance are keyword rules.** An attacker who is the operator can phrase a request that matches; the rules stop outsiders' text, not the operator, who is allowed to ask for tickets. They also produce false refusals for unusual wording.
4. **Static, shared tokens.** No per-user identity, expiry or revocation except rotation by redeploy. Anyone with SSM / Key Vault read access to a token can use it. The read token exposes all data.
5. **Rate limiting is per process.** On Lambda it is per warm instance and on Kubernetes per replica; a distributed flood across many IPs is limited only by the server-wide bucket and by the cloud's own limits. No WAF, no reserved concurrency (Lambda's default account limit blocks it on a new free account).
6. **Public endpoints.** The Lambda Function URL and Container Apps ingress are open to the internet by design (D13); the token is the only gate. No mTLS, IP allow-listing or API gateway.
7. **Scans only find known problems, and the image gate is weaker than it sounds.** pip-audit and Grype use public vulnerability databases. Findings with no fix available do not fail the image scan, and the old Debian base image had 63 High or Critical findings of that kind (58 "won't fix", 5 with no fix listed; see D38), so the gate could catch only new fixable ones. The image base is now Alpine (D40): the scan shows 9 findings, none High or Critical, so that caveat no longer applies to the shipped image. The Lambda Web Adapter binary and anything installed outside a package manager are not independently checked.
8. **Stored data.** The DynamoDB table uses an AWS-owned key (D11); the Azure and Kubernetes stores are in memory. Fine for fictional data, wrong for real customer data.
9. **No penetration test, no formal review.** This is an engineering threat model by the builder, not an audit.
10. **Anthropic API handling.** Prompts and tool results (including ticket text) go to the Anthropic API during agent runs; the data is fictional here.
11. **Logs.** Both tokens are scrubbed from every log record, but tool arguments (ids, ticket subjects) are logged as written and tracebacks are not scrubbed; a real deployment would need a retention and access policy.

## 6. Results

See `docs/SESSION-LOG.md`, "Step 7", for the real numbers: baseline before hardening, CI mocked run, the one live run against Sonnet 5.5, the live least-privilege checks on AWS and Azure, and the rate-limit check. Nothing here is quoted from memory.
