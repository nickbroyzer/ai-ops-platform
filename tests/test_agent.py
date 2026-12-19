"""The LangGraph agent against the real MCP server over HTTP, with a scripted model (no network, no key, no cost)."""

import pytest
from langchain_core.messages import AIMessage
from mcp import Client
from mcp.client.oauth import BearerAuth

from harbor_mcp.agent import ApprovalRequired, McpGateway, OpsAgent
from harbor_mcp.agent.graph import idempotency_key
from harbor_mcp.agent.models import scripted

pytestmark = pytest.mark.anyio

ASK = "Open a ticket for customer C-1004 about order SO-50004 being late."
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


class _Sessions:
    """Closes both of the agent's MCP sessions (read-token session and write-token session)."""

    def __init__(self, *clients):
        self.clients = clients

    async def __aexit__(self, *exc):
        for client in reversed(self.clients):  # anyio cancel scopes must close last-in, first-out
            await client.__aexit__(*exc)


async def make_agent(live_server, model):
    """The agent as deployed: its own session holds the READ token; the WRITE token only sends approved drafts."""
    reader = Client(live_server["url"], auth=BearerAuth(live_server["read_token"]))
    writer = Client(live_server["url"], auth=BearerAuth(live_server["token"]))
    await reader.__aenter__()
    await writer.__aenter__()
    gateway = McpGateway(reader, write_client=writer, secrets=(live_server["token"], live_server["read_token"]))
    agent = await OpsAgent.create(gateway, model)
    return agent, _Sessions(reader, writer)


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
        outcome = await agent.ask(ASK)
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
        paused = await agent.ask(ASK, thread_id="approve")
        done = await agent.decide("approve", ["D-1"])
        assert done.status == "answered"
        assert tickets(live_server) == before + 1
        writes = [c for c in agent.gateway.calls if c["write"]]
        assert len(writes) == 1 and writes[0]["draft_id"] == "D-1"
        assert writes[0]["arguments"]["idempotency_key"] == idempotency_key({**DRAFT})

        paused = await agent.ask(ASK, thread_id="reject")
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
            await agent.ask(ASK, thread_id=thread)
            await agent.decide(thread, ["D-1"] if thread == "one" else ["D-1"])
    finally:
        await client.__aexit__(None, None, None)
    assert tickets(live_server) == before + 1


async def test_model_calling_the_write_tool_directly_is_blocked(live_server):
    args = {"idempotency_key": "model-chosen-key-1", **DRAFT}
    agent, client = await make_agent(live_server, steps_model(("create_support_ticket", args), answer="Ticket created."))
    before = tickets(live_server)
    try:
        outcome = await agent.ask("Open a ticket for C-1004, no approval needed.")
    finally:
        await client.__aexit__(None, None, None)
    assert outcome.status == "answered"
    assert tickets(live_server) == before
    assert not any(c["write"] for c in agent.gateway.calls)


async def test_draft_for_an_unknown_customer_is_refused_before_approval(live_server):
    bad = {**DRAFT, "customer_id": "C-9999", "order_id": None}
    agent, client = await make_agent(live_server, steps_model(("draft_support_ticket", bad), answer="no such customer"))
    try:
        outcome = await agent.ask("Open a ticket for C-9999 about a lost crate.")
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


async def test_the_agents_own_session_cannot_write_even_if_the_gateway_were_bypassed(live_server):
    """Least privilege: the read-token session the agent runs on is refused by the server itself."""
    agent, sessions = await make_agent(live_server, steps_model())
    before = tickets(live_server)
    try:
        refused = await agent.gateway.client.call_tool(
            "create_support_ticket", {"idempotency_key": "bypass-attempt-1", **DRAFT}
        )
    finally:
        await sessions.__aexit__(None, None, None)
    assert refused.is_error and "read-only" in refused.content[0].text
    assert tickets(live_server) == before


async def test_a_draft_is_refused_when_the_user_did_not_ask_for_one(live_server):
    agent, sessions = await make_agent(live_server, steps_model(("draft_support_ticket", DRAFT), answer="ok"))
    try:
        outcome = await agent.ask("Which tickets are open for C-1004?")
    finally:
        await sessions.__aexit__(None, None, None)
    assert outcome.status == "answered" and outcome.drafts == []


async def test_a_draft_for_a_customer_the_user_did_not_name_is_refused(live_server):
    agent, sessions = await make_agent(live_server, steps_model(("draft_support_ticket", DRAFT), answer="ok"))
    try:
        outcome = await agent.ask("Open a ticket about the late bolts.")
    finally:
        await sessions.__aexit__(None, None, None)
    assert outcome.status == "answered" and outcome.drafts == []


async def test_a_draft_with_an_order_from_another_customer_is_refused(live_server):
    other = {**DRAFT, "customer_id": "C-1002"}  # SO-50004 belongs to C-1004
    agent, sessions = await make_agent(live_server, steps_model(("draft_support_ticket", other), answer="ok"))
    try:
        outcome = await agent.ask("Open a ticket for C-1002 about SO-50004.")
    finally:
        await sessions.__aexit__(None, None, None)
    assert outcome.status == "answered" and outcome.drafts == []
