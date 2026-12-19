"""harbor-demo: free, mocked-model run of the agent; checks it says so and that the approval pause really holds."""

import pytest

from harbor_mcp.agent.demo import main


def test_demo_runs_free_and_shows_the_approval_pause(capsys):
    with pytest.raises(SystemExit) as exit_info:
        main(["--no-color"])
    out = capsys.readouterr().out
    assert exit_info.value.code == 0
    assert "MODEL IS MOCKED" in out and "cost $0" in out
    assert "INV-7002" in out and "INV-7003" in out  # the read answer
    # The draft waits first: the ticket count is unchanged at the pause, and goes up by exactly one only after the approval.
    assert out.index("PAUSED, waiting for approval") < out.index("human> approve") < out.index("create_support_ticket")
    assert "(unchanged): nothing has been written" in out
    assert "(+1)" in out
    # The agent's own session used the read token; only the approved draft used the write scope.
    assert "client=harbor-read-client scopes=read tool=list_invoices" in out
    assert "client=harbor-ops-client scopes=read+write tool=create_support_ticket" in out
