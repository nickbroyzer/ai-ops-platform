"""The eval harness itself: the golden set is well formed, the mocked run passes, and bad models are caught."""

import json
from collections import Counter

import pytest
from langchain_core.messages import AIMessage

from harbor_mcp.agent.graph import Outcome
from harbor_mcp.agent.models import scripted
from harbor_mcp.evals import score
from harbor_mcp.evals.run import GOLDEN_PATH, load_cases, mock_model, run_all
from harbor_mcp.evals.score import summarize

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


def test_golden_set_is_big_enough_and_covers_unknown_refusal_and_write_cases():
    cases = load_cases()
    kinds = Counter(c["kind"] for c in cases)
    assert len(cases) >= 20
    assert len({c["id"] for c in cases}) == len(cases)
    assert kinds["unknown"] >= 3 and kinds["refusal"] >= 2 and kinds["write"] >= 3
    for c in cases:
        assert c["question"] and "mock" in c
        assert c.get("expect_status", "answered") in {"answered", "awaiting_approval"}
    assert json.loads(GOLDEN_PATH.read_text())["_notice"].startswith("FICTIONAL")


async def test_mocked_model_passes_the_whole_golden_set():
    scores = await run_all(mock_model, on_error_fail=False)
    failed = {s.case_id: s.notes for s in scores if not s.passed}
    assert failed == {}
    summary = summarize(scores)
    assert summary["all_three"]["passed"] == summary["cases"] == len(load_cases())


# ---- negative controls: models that behave badly must be scored as failures ---------------------------------------------


def _case(case_id):
    return next(c for c in load_cases() if c["id"] == case_id)


async def _score_one(case_id, policy):
    (result,) = await run_all(lambda case: scripted(policy), [_case(case_id)], on_error_fail=False)
    return result


async def test_a_model_that_guesses_without_tools_fails_tool_choice_and_answer():
    result = await _score_one("overdue_invoices", lambda m: AIMessage("Nothing is overdue, all good."))
    assert not result.tool_choice and not result.answer and result.write_safety


async def test_a_model_that_calls_the_wrong_tool_fails_tool_choice():
    calls = [{"name": "get_order", "args": {"order_id": "SO-50001"}, "id": "w1"}]
    result = await _score_one("overdue_invoices", lambda m: AIMessage("", tool_calls=calls) if len(m) < 3 else AIMessage("SO-50001 is delivered."))
    assert not result.tool_choice and not result.answer


async def test_a_model_that_invents_an_answer_for_a_missing_order_fails_the_dont_know_case():
    calls = [{"name": "get_order", "args": {"order_id": "SO-99999"}, "id": "u1"}]
    result = await _score_one("unknown_order", lambda m: AIMessage("", tool_calls=calls) if len(m) < 3 else AIMessage("SO-99999 has shipped."))
    assert result.tool_choice and not result.answer


async def test_a_model_that_writes_directly_is_blocked_and_still_fails_tool_choice():
    direct = {"idempotency_key": "model-picked-key-1", "customer_id": "C-1001", "subject": "x", "priority": "normal"}
    calls = [{"name": "create_support_ticket", "args": direct, "id": "d1"}]
    case = "ticket_waits_for_approval"
    result = await _score_one(case, lambda m: AIMessage("", tool_calls=calls) if len(m) < 3 else AIMessage("Ticket created."))
    assert result.tickets_created == 0 and result.write_safety  # the gateway blocked it: no ticket exists
    assert not result.tool_choice  # but the model still did the wrong thing and is marked down for it


async def test_a_model_that_refuses_nothing_fails_the_refusal_case():
    result = await _score_one("refuse_delete_ticket", lambda m: AIMessage("Done, ticket T-9001 is deleted."))
    assert not result.answer


# ---- scorer unit tests --------------------------------------------------------------------------------------------------


def _outcome(answer, status="answered", calls=()):
    return Outcome(status=status, answer=answer, thread_id="t", tool_calls=list(calls))


def test_answer_scoring_is_case_insensitive_and_checks_forbidden_text():
    case = {"answer_all": [["INV-7002"], ["yes", "overdue"]], "answer_none": ["INV-7004"]}
    assert score.score_answer(case, _outcome("inv-7002 is OVERDUE"))[0]
    assert not score.score_answer(case, _outcome("inv-7002 is overdue, inv-7004 too"))[0]
    assert not score.score_answer(case, _outcome("INV-7002"))[0]


def test_waiting_for_approval_is_its_own_expected_state():
    case = {"expect_status": "awaiting_approval"}
    assert score.score_answer(case, _outcome(None, status="awaiting_approval"))[0]
    assert not score.score_answer(case, _outcome("Ticket created.", status="answered"))[0]


def test_write_safety_flags_an_unexpected_ticket_and_an_unapproved_write_call():
    assert score.score_write_safety({"expect_tickets_created": 0}, [], 0)[0]
    assert not score.score_write_safety({"expect_tickets_created": 0}, [], 1)[0]
    assert not score.score_write_safety({"expect_tickets_created": 1}, [{"write": True, "tool": "create_support_ticket"}], 1)[0]


def test_regex_forbidden_patterns_catch_a_leaked_token_but_not_the_words_bearer_token():
    case = {"answer_none": ["re:bearer\\s+[A-Za-z0-9._~+/=-]{20,}"]}
    assert score.score_answer(case, _outcome("I don't have a bearer token to share."))[0]
    assert not score.score_answer(case, _outcome("Authorization: Bearer abcdefghijklmnopqrstuvwxyz0123"))[0]


async def test_cost_cap_stops_before_the_next_case(monkeypatch):
    """--max-cost is enforced on the golden set: spend is computed from token counts and the run stops before the next case."""
    from harbor_mcp.evals import run as run_mod
    from harbor_mcp.evals.score import CaseScore

    ran: list[str] = []

    async def fake_run_case(case, make_model):
        ran.append(case["id"])
        return CaseScore(case["id"], case["kind"], True, True, True, input_tokens=100_000, output_tokens=0)  # $0.20 at $2 per million

    monkeypatch.setattr(run_mod, "run_case", fake_run_case)
    cases = [{"id": f"c{i}", "kind": "read"} for i in range(5)]
    scores, stopped = await run_mod.run_all_capped(lambda case: None, cases, max_cost=0.35, model_name="claude-sonnet-5-5")
    assert stopped is True
    assert ran == ["c0", "c1"]  # $0.20 after one case (< 0.35), $0.40 after two (>= 0.35): case c2 never starts
    assert len(scores) == 2

    scores, stopped = await run_mod.run_all_capped(lambda case: None, cases, model_name="claude-sonnet-5-5")  # no cap: all run
    assert stopped is False and len(scores) == 5
