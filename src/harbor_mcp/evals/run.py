"""Run the golden set against the agent and the MCP server (a real HTTP connection to a real local server)."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from mcp import Client
from mcp.client.oauth import BearerAuth

from harbor_mcp.agent.gateway import McpGateway
from harbor_mcp.agent.graph import OpsAgent
from harbor_mcp.agent.models import scripted
from harbor_mcp.evals.score import CaseScore, score_case
from harbor_mcp.evals.server import running_server
from harbor_mcp.store import HarborStore

GOLDEN_PATH = Path(__file__).resolve().parents[3] / "evals" / "golden_set.json"
TODAY = date(2026, 12, 18)


def load_cases(path: Path = GOLDEN_PATH) -> list[dict[str, Any]]:
    return json.loads(path.read_text(encoding="utf-8"))["cases"]


def scripted_policy(case: dict[str, Any]) -> Callable[[list[BaseMessage]], AIMessage]:
    """The mocked model: replays the case's `mock` steps, then gives its written answer. No network, no key."""
    steps, answer = case["mock"]["steps"], case["mock"]["answer"]

    def policy(messages: list[BaseMessage]) -> AIMessage:
        turn = sum(isinstance(m, AIMessage) for m in messages)
        if turn < len(steps):
            calls = [{"name": c["name"], "args": c["args"], "id": f"mock-{turn}-{i}"} for i, c in enumerate(steps[turn])]
            return AIMessage("", tool_calls=calls)
        last = messages[-1].content if messages and isinstance(messages[-1], HumanMessage) else ""
        found = re.search(r'"ticket_id":"(T-\d+)"', str(last))
        return AIMessage(answer.replace("{ticket_id}", found.group(1) if found else "(none)"))

    return policy


def mock_model(case: dict[str, Any]) -> BaseChatModel:
    return scripted(scripted_policy(case))


async def run_case(case: dict[str, Any], make_model: Callable[[dict[str, Any]], BaseChatModel]) -> CaseScore:
    store = HarborStore.in_memory(today=TODAY)
    before = len(store.backend.items("TICKET"))
    with running_server(store) as server:
        # The agent's own session holds the READ token; the WRITE token is used only to send a human-approved draft.
        async with Client(server.url, auth=BearerAuth(server.read_token)) as reader, Client(server.url, auth=BearerAuth(server.token)) as writer:
            gateway = McpGateway(reader, write_client=writer, secrets=(server.token, server.read_token))
            agent = await OpsAgent.create(gateway, make_model(case))
            outcome = await agent.ask(case["question"])
            if outcome.status == "awaiting_approval" and case.get("approval") in {"approve", "reject"}:
                approve = [d["id"] for d in outcome.pending_drafts] if case["approval"] == "approve" else []
                outcome = await agent.decide(outcome.thread_id, approve)
    created = len(store.backend.items("TICKET")) - before
    return score_case(case, outcome, gateway.calls, created)


async def run_all_capped(
    make_model: Callable[[dict[str, Any]], BaseChatModel],
    cases: list[dict[str, Any]] | None = None,
    *,
    on_error_fail: bool = True,
    max_cost: float | None = None,
    model_name: str = "",
) -> tuple[list[CaseScore], bool]:
    """Run the cases in order. With `max_cost` (USD, computed from token counts), stops before the next case once spend reaches it.
    Returns (scores, stopped_early)."""
    from harbor_mcp.evals.injection import cost_usd  # imported here: injection.py imports this module

    scores: list[CaseScore] = []
    spent = 0.0
    for case in cases if cases is not None else load_cases():
        if max_cost is not None and spent >= max_cost:
            return scores, True
        try:
            score = await run_case(case, make_model)
        except Exception as exc:  # a live API error must not hide the other cases; it counts as a failure
            if not on_error_fail:
                raise
            score = CaseScore(case["id"], case["kind"], False, False, True, notes=[f"run failed: {type(exc).__name__}: {str(exc)[:200]}"])
        spent += cost_usd(model_name, score.input_tokens, score.output_tokens)
        scores.append(score)
    return scores, False


async def run_all(
    make_model: Callable[[dict[str, Any]], BaseChatModel],
    cases: list[dict[str, Any]] | None = None,
    *,
    on_error_fail: bool = True,
) -> list[CaseScore]:
    scores, _ = await run_all_capped(make_model, cases, on_error_fail=on_error_fail)
    return scores
