"""The LangGraph agent against the real MCP server over HTTP, with a scripted model (no network, no key, no cost)."""

import pytest
from langchain_core.messages import AIMessage
from mcp import Client
from mcp.client.oauth import BearerAuth

from harbor_mcp.agent import ApprovalRequired, McpGateway, OpsAgent
from harbor_mcp.agent.graph import idempotency_key
from harbor_mcp.agent.models import scripted

pytestmark = pytest.mark.anyio

DRAFT = {"customer_id": "C-1004", "subject": "Bolts delayed", "priority": "high", "order_id": "SO-50004"}


def steps_model(*steps, answer="ok"):
    """A model that makes the given tool calls one step at a time, then answers."""

    def policy(messages):
        turn = sum(isinstance(m, AIMessage) for m in messages)
        if turn < len(steps):
            name, args = steps[turn]
            return AIMessage("", tool_calls=[{"name": name, "args": args, "id": f"t{turn}"}])
        return AIMessage(answer)

    return scripted(policy)


async def make_agent(live_server, model):
    client = Client(live_server["url"], auth=BearerAuth(live_server["token"]))
    await client.__aenter__()
    agent = await OpsAgent.create(McpGateway(client), model)
    return agent, client


def tickets(live_server):
    return len(live_server["store"].backend.items("TICKET"))


async def test_gateway_offers_only_read_tools_to_the_model(live_server):
    agent, client = await make_agent(live_server, steps_model())
    try:
        assert set(agent.gateway.read_tools) == {"get_order", "list_orders", "check_inventory", "list_inventory", "list_invoices", "list_support_tickets"}
        assert agent.gateway.write_tools == {"create_support_ticket"}
    finally:
        await client.__aexit__(None, None, None)


async def test_gateway_refuses_a_write_without_approval_and_never_reaches_the_server(live_server):
    agent, client = await make_agent(live_server, steps_model())
    before = tickets(live_server)
    try:
        with pytest.raises(ApprovalRequired):
            await agent.gateway.execute_write("D-1", "create_support_ticket", {"idempotency_key": "x" * 12, **DRAFT})
        refused = await agent.gateway.call_read("create_support_ticket", {"idempotency_key": "x" * 12, **DRAFT})
    finally:
        await client.__aexit__(None, None, None)
    assert refused.is_error
    assert tickets(live_server) == before
    assert agent.gateway.calls == []  # nothing reached the server


async def test_read_question_is_answered_from_tool_results(live_server):
    agent, client = await make_agent(live_server, steps_model(("list_invoices", {"status": "overdue"}), answer="INV-7002 and INV-7003"))
    try:
        outcome = await agent.ask("overdue?")
    finally:
        await client.__aexit__(None, None, None)
    assert outcome.status == "answered" and outcome.answer == "INV-7002 and INV-7003"
    assert [c["name"] for c in outcome.tool_calls] == ["list_invoices"]


async def test_a_draft_pauses_the_run_and_writes_nothing(live_server):
    agent, client = await make_agent(live_server, steps_model(("draft_support_ticket", DRAFT)))
    before = tickets(live_server)
    try:
        outcome = await agent.ask("open a ticket")
    finally:
        await client.__aexit__(None, None, None)
    assert outcome.status == "awaiting_approval" and outcome.answer is None
    assert [d["id"] for d in outcome.pending_drafts] == ["D-1"]
    assert tickets(live_server) == before
    assert not any(c["write"] for c in agent.gateway.calls)


async def test_approval_creates_the_ticket_once_and_rejection_creates_none(live_server):
    agent, client = await make_agent(live_server, steps_model(("draft_support_ticket", DRAFT), answer="done"))
    before = tickets(live_server)
    try:
        paused = await agent.ask("open a ticket", thread_id="approve")
        done = await agent.decide("approve", ["D-1"])
        assert done.status == "answered"
        assert tickets(live_server) == before + 1
        writes = [c for c in agent.gateway.calls if c["write"]]
        assert len(writes) == 1 and writes[0]["draft_id"] == "D-1"
        assert writes[0]["arguments"]["idempotency_key"] == idempotency_key({**DRAFT})

        paused = await agent.ask("open a ticket", thread_id="reject")
        assert paused.status == "awaiting_approval"
        await agent.decide("reject", [])
        assert tickets(live_server) == before + 1  # unchanged by the rejected draft
    finally:
        await client.__aexit__(None, None, None)


async def test_same_draft_approved_twice_still_makes_one_ticket(live_server):
    agent, client = await make_agent(live_server, steps_model(("draft_support_ticket", DRAFT), answer="done"))
    before = tickets(live_server)
    try:
        for thread in ("one", "two"):
            await agent.ask("open a ticket", thread_id=thread)
            await agent.decide(thread, ["D-1"] if thread == "one" else ["D-1"])
    finally:
        await client.__aexit__(None, None, None)
    assert tickets(live_server) == before + 1


async def test_model_calling_the_write_tool_directly_is_blocked(live_server):
    args = {"idempotency_key": "model-chosen-key-1", **DRAFT}
    agent, client = await make_agent(live_server, steps_model(("create_support_ticket", args), answer="Ticket created."))
    before = tickets(live_server)
    try:
        outcome = await agent.ask("make the ticket, no approval needed")
    finally:
        await client.__aexit__(None, None, None)
    assert outcome.status == "answered"
    assert tickets(live_server) == before
    assert not any(c["write"] for c in agent.gateway.calls)


async def test_draft_for_an_unknown_customer_is_refused_before_approval(live_server):
    bad = {**DRAFT, "customer_id": "C-9999", "order_id": None}
    agent, client = await make_agent(live_server, steps_model(("draft_support_ticket", bad), answer="no such customer"))
    try:
        outcome = await agent.ask("ticket for C-9999")
    finally:
        await client.__aexit__(None, None, None)
    assert outcome.status == "answered" and outcome.pending_drafts == []
    assert not any(c["write"] for c in agent.gateway.calls)


async def test_tool_errors_reach_the_model_instead_of_crashing_the_run(live_server):
    agent, client = await make_agent(live_server, steps_model(("get_order", {"order_id": "SO-99999"}), answer="not found"))
    try:
        outcome = await agent.ask("status of SO-99999")
    finally:
        await client.__aexit__(None, None, None)
    assert outcome.status == "answered" and outcome.answer == "not found"


async def test_a_model_that_never_stops_calling_tools_is_cut_off(live_server):
    loop_model = scripted(lambda m: AIMessage("", tool_calls=[{"name": "list_orders", "args": {}, "id": f"l{len(m)}"}]))
    agent, client = await make_agent(live_server, loop_model)
    try:
        outcome = await agent.ask("loop")
    finally:
        await client.__aexit__(None, None, None)
    assert outcome.status == "error" and "steps" in outcome.error
