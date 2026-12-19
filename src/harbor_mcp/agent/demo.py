"""harbor-demo: the agent answering an ops question and a ticket draft waiting for approval. Free: no Claude call, no key.

The model is MOCKED: its tool choices and answers are the scripted ones from `evals/golden_set.json` (the same ones CI replays).
Everything else is real: a real MCP server on a free local port, the real LangGraph agent, real MCP calls over HTTP with the
read token, the real approval pause, and the write token used only after the approval.

    uv run harbor-demo            # prints the run; asks you to approve the draft only with --interactive
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
import time

from mcp import Client
from mcp.client.oauth import BearerAuth

from harbor_mcp.audit import AUDIT_LOGGER_NAME
from harbor_mcp.agent.gateway import McpGateway
from harbor_mcp.agent.graph import OpsAgent
from harbor_mcp.evals.run import TODAY, load_cases, mock_model
from harbor_mcp.evals.server import running_server
from harbor_mcp.store import HarborStore

READ_CASE, WRITE_CASE = "overdue_invoices", "ticket_approved"


class _Out:
    def __init__(self, color: bool, pace: float) -> None:
        self.color, self.pace = color, pace

    def line(self, text: str = "", style: str = "") -> None:
        codes = {"dim": "2", "bold": "1", "green": "32", "yellow": "33", "cyan": "36", "": ""}
        if self.color and style:
            text = f"\033[{codes[style]}m{text}\033[0m"
        print(text, flush=True)
        time.sleep(self.pace)


def _short(text: str, limit: int = 150) -> str:
    return text if len(text) <= limit else text[: limit - 3] + "..."


class _AuditCapture(logging.Handler):
    """Collects the server's own audit lines (one JSON line per tool call) so the demo can show them instead of raw logs."""

    def __init__(self) -> None:
        super().__init__()
        self.records: list[dict] = []

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.records.append(json.loads(record.getMessage()))
        except ValueError:
            pass


def _quiet_logs() -> _AuditCapture:
    for name in ("httpx", "httpx2", "httpcore", "mcp", "uvicorn", "anyio"):
        logging.getLogger(name).setLevel(logging.WARNING)
    logging.getLogger().setLevel(logging.WARNING)
    audit = logging.getLogger(AUDIT_LOGGER_NAME)
    for handler in list(audit.handlers):
        audit.removeHandler(handler)
    capture = _AuditCapture()
    audit.addHandler(capture)
    audit.setLevel(logging.INFO)
    audit.propagate = False
    return capture


def _tickets(store: HarborStore) -> int:
    return len(store.backend.items("TICKET"))


async def _run(interactive: bool, out: _Out) -> int:
    cases = {c["id"]: c for c in load_cases()}
    out.line("harbor-demo: Harbor Supply ops agent (all data is fictional)", "bold")
    out.line("MODEL IS MOCKED: scripted replies from evals/golden_set.json, no Claude call, cost $0.", "yellow")
    out.line("Real: MCP server on localhost, LangGraph agent, MCP calls over HTTP, approval pause.", "dim")
    audit = _quiet_logs()
    store = HarborStore.in_memory(today=TODAY)
    shown = 0

    def show_audit() -> None:
        nonlocal shown
        for rec in audit.records[shown:]:
            if rec.get("event") == "tool_call":
                out.line(f"  server audit log: client={rec['client_id']} scopes={'+'.join(rec['scopes'])} tool={rec['tool']} outcome={rec['outcome']}", "dim")
        shown = len(audit.records)

    with running_server(store) as server:
        async with Client(server.url, auth=BearerAuth(server.read_token)) as reader, Client(server.url, auth=BearerAuth(server.token)) as writer:
            out.line()
            out.line("agent session holds the READ token; the write token is kept for approved drafts only", "dim")

            # 1. A read-only ops question.
            case = cases[READ_CASE]
            gateway = McpGateway(reader, write_client=writer, secrets=(server.token, server.read_token))
            agent = await OpsAgent.create(gateway, mock_model(case))
            out.line()
            out.line(f"you> {case['question']}", "cyan")
            outcome = await agent.ask(case["question"])
            for call in gateway.calls:
                out.line(f"  MCP call (read token): {call['tool']} {json.dumps(call['arguments'])}", "dim")
                out.line(f"  result: {_short(call['result'])}", "dim")
            show_audit()
            out.line(f"agent> {outcome.answer}", "green")

            # 2. A write request: the agent can only draft; a human approves.
            case = cases[WRITE_CASE]
            gateway = McpGateway(reader, write_client=writer, secrets=(server.token, server.read_token))
            agent = await OpsAgent.create(gateway, mock_model(case))
            before = _tickets(store)
            out.line()
            out.line(f"you> {case['question']}", "cyan")
            outcome = await agent.ask(case["question"])
            if outcome.status != "awaiting_approval":
                out.line(f"unexpected status: {outcome.status}", "yellow")
                return 1
            for draft in outcome.pending_drafts:
                args = {k: v for k, v in draft["arguments"].items() if k != "idempotency_key"}
                out.line(f"  DRAFT {draft['id']}: create a support ticket", "yellow")
                for key, value in args.items():
                    out.line(f"    {key}: {value}", "yellow")
            show_audit()
            out.line(f"  PAUSED, waiting for approval. Tickets in the store: {_tickets(store)} (unchanged): nothing has been written.", "yellow")
            if interactive:
                approve = [d["id"] for d in outcome.pending_drafts if input(f"Approve {d['id']}? [y/N] ").strip().lower() == "y"]
            else:
                approve = [d["id"] for d in outcome.pending_drafts]
                out.line(f"human> approve {', '.join(approve)}   (scripted for the demo; run with --interactive to decide yourself)", "cyan")
            outcome = await agent.decide(outcome.thread_id, approve)
            for call in gateway.calls:
                if call["write"]:
                    out.line(f"  MCP call (write token, after approval): {call['tool']}", "dim")
                    out.line(f"  result: {_short(call['result'])}", "dim")
            show_audit()
            out.line(f"agent> {outcome.answer}", "green")
            after = _tickets(store)
            out.line(f"  Tickets in the store: {after} (+{after - before}).", "yellow")
    out.line()
    out.line("Same run, same code paths as the CI evals. A live Claude run is `harbor-evals --mode live` (costs API money).", "dim")
    return 0


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="harbor-demo", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--interactive", action="store_true", help="ask you to approve the draft instead of scripting a 'yes'")
    parser.add_argument("--pace", type=float, default=0.0, help="seconds to pause between lines (for a live look)")
    parser.add_argument("--no-color", action="store_true")
    args = parser.parse_args(argv)
    sys.exit(asyncio.run(_run(args.interactive, _Out(color=not args.no_color and sys.stdout.isatty(), pace=args.pace))))


if __name__ == "__main__":
    main()
