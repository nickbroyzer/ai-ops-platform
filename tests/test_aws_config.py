"""AWS-specific wiring, against moto's in-process fake of AWS (no network, no account, no cost)."""

import boto3
import pytest
from moto import mock_aws

from harbor_mcp.dynamo import DynamoBackend
from harbor_mcp.server import load_store, load_token
from harbor_mcp.store import load_sample
from tests.conftest import TABLE, make_dynamo_table


@pytest.fixture
def aws(monkeypatch):
    for var in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SECURITY_TOKEN", "AWS_SESSION_TOKEN"):
        monkeypatch.setenv(var, "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-2")
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    monkeypatch.delenv("HARBOR_MCP_TOKEN", raising=False)
    with mock_aws():
        yield


def test_token_is_read_from_ssm_secure_string(aws, monkeypatch):
    boto3.client("ssm").put_parameter(
        Name="/harbor-supply/mcp-token", Value="t" * 40, Type="SecureString", Overwrite=True
    )
    monkeypatch.setenv("HARBOR_MCP_TOKEN_SSM_PARAM", "/harbor-supply/mcp-token")
    assert load_token() == "t" * 40


def test_server_refuses_to_start_without_a_token(aws, monkeypatch):
    monkeypatch.delenv("HARBOR_MCP_TOKEN_SSM_PARAM", raising=False)
    with pytest.raises(SystemExit):
        load_token()


def test_dynamodb_store_selected_by_env(aws, monkeypatch):
    DynamoBackend(TABLE, resource=make_dynamo_table()).seed(load_sample())
    monkeypatch.setenv("HARBOR_STORE", "dynamodb")
    monkeypatch.setenv("HARBOR_DDB_TABLE", TABLE)
    store = load_store()
    assert store.get_order("SO-50001")["total"] == 772


def test_reseeding_keeps_created_tickets_and_counter(aws):
    backend = DynamoBackend(TABLE, resource=make_dynamo_table())
    backend.seed(load_sample())
    from harbor_mcp.store import HarborStore

    store = HarborStore(backend)
    first = store.create_ticket(idempotency_key="reseed-test-01", customer_id="C-1001", subject="Keep me")
    backend.seed(load_sample())  # every deploy re-runs the seed
    assert backend.get("TICKET", first.ticket["ticket_id"])["subject"] == "Keep me"
    second = store.create_ticket(idempotency_key="reseed-test-02", customer_id="C-1001", subject="Next")
    assert int(second.ticket["ticket_id"].removeprefix("T-")) > int(first.ticket["ticket_id"].removeprefix("T-"))
