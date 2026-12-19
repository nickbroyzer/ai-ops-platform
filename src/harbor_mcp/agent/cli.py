"""harbor-agent: ask the Harbor Supply ops agent a question from the terminal.

    ANTHROPIC_API_KEY=... HARBOR_MCP_URL=https://.../mcp HARBOR_MCP_TOKEN=... harbor-agent "Which invoices are overdue?"
    (add HARBOR_MCP_READ_TOKEN=... so the agent reads with the read-only token and the write token is used only after you approve)
    ANTHROPIC_API_KEY=... harbor-agent --local "Open a ticket for C-1004 about SO-50004"   # bundled sample data, local server

Any ticket the agent drafts is shown to you and only created if you type y.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from datetime import date

from mcp import Client
from mcp.client.oauth import BearerAuth

from harbor_mcp.agent.gateway import McpGateway
from harbor_mcp.agent.graph import OpsAgent, Outcome
from harbor_mcp.agent.models import build_claude


def _ask_human(outcome: Outcome) -> list[str]:
    approved = []
    for draft in outcome.pending_drafts:
        args = {k: v for k, v in draft["arguments"].items() if k != "idempotency_key"}
        print(f"\nDRAFT {draft['id']}: create a support ticket\n{json.dumps(args, indent=2)}")
        if input(f"Approve {draft['id']}? [y/N] ").strip().lower() == "y":
            approved.append(draft["id"])
    return approved


async def _session(question: str, url: str, token: str, read_token: str | None, model_name: str | None) -> None:
    """`token` is the write token. With `read_token`, the agent's own session can only read; the write token is used
    only to send a draft you approved."""
    secrets = tuple(s for s in (token, read_token, os.environ.get("ANTHROPIC_API_KEY")) if s)
    async with Client(url, auth=BearerAuth(read_token or token)) as reader, Client(url, auth=BearerAuth(token)) as writer:
        agent = await OpsAgent.create(McpGateway(reader, write_client=writer, secrets=secrets), build_claude(model_name))
        outcome = await agent.ask(question)
        while outcome.status == "awaiting_approval":
            outcome = await agent.decide(outcome.thread_id, _ask_human(outcome))
        print("\n" + (outcome.answer or f"[{outcome.status}] {outcome.error or ''}"))


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="harbor-agent", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("question")
    parser.add_argument("--local", action="store_true", help="start a local MCP server on the bundled sample data and use it")
    parser.add_argument("--model", help="Claude model id (default: HARBOR_AGENT_MODEL or the built-in default)")
    args = parser.parse_args(argv)

    if args.local:
        from harbor_mcp.evals.server import running_server
        from harbor_mcp.store import HarborStore

        with running_server(HarborStore.in_memory(today=date.today())) as server:
            asyncio.run(_session(args.question, server.url, server.token, server.read_token, args.model))
        return
    url, token = os.environ.get("HARBOR_MCP_URL"), os.environ.get("HARBOR_MCP_TOKEN")
    if not url or not token:
        sys.exit("Set HARBOR_MCP_URL and HARBOR_MCP_TOKEN, or use --local.")
    asyncio.run(_session(args.question, url, token, os.environ.get("HARBOR_MCP_READ_TOKEN"), args.model))


if __name__ == "__main__":
    main()
