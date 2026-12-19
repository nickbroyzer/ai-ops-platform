import json
import secrets
import socket
import threading
import time
from collections.abc import Iterator
from datetime import date

import httpx2
import pytest
import uvicorn

from harbor_mcp.audit import AUDIT_LOGGER_NAME
from harbor_mcp.server import build_app
from harbor_mcp.store import HarborStore, load_sample

TABLE = "harbor-supply-test"


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def make_dynamo_table():
    import boto3

    ddb = boto3.resource("dynamodb", region_name="us-east-2")
    ddb.create_table(
        TableName=TABLE,
        KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}, {"AttributeName": "sk", "KeyType": "RANGE"}],
        AttributeDefinitions=[
            {"AttributeName": "pk", "AttributeType": "S"},
            {"AttributeName": "sk", "AttributeType": "S"},
        ],
        BillingMode="PROVISIONED",
        ProvisionedThroughput={"ReadCapacityUnits": 5, "WriteCapacityUnits": 5},
    )
    return ddb


@pytest.fixture(params=["memory", "dynamodb"])
def store(request, monkeypatch) -> Iterator[HarborStore]:
    """A fresh store per test, on each backend, with a fixed 'today' so new tickets are predictable.

    The DynamoDB backend runs against moto's in-process fake of AWS: no network, no account, no cost.
    """
    today = date(2026, 12, 18)
    if request.param == "memory":
        yield HarborStore.in_memory(today=today)
        return
    from moto import mock_aws

    from harbor_mcp.dynamo import DynamoBackend

    for var in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SECURITY_TOKEN", "AWS_SESSION_TOKEN"):
        monkeypatch.setenv(var, "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-2")
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    with mock_aws():
        ddb = make_dynamo_table()
        backend = DynamoBackend(TABLE, resource=ddb)
        backend.seed(load_sample())
        yield HarborStore(backend, today=today)


@pytest.fixture
def audit_records(caplog: pytest.LogCaptureFixture):
    """Return a function that gives every audit line logged so far, parsed from JSON."""
    caplog.set_level("INFO", logger=AUDIT_LOGGER_NAME)

    def read() -> list[dict]:
        return [json.loads(r.getMessage()) for r in caplog.records if r.name == AUDIT_LOGGER_NAME]

    return read


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def live_server(store: HarborStore) -> Iterator[dict]:
    """Run the real app with uvicorn on a free local port, over real HTTP."""
    token = secrets.token_urlsafe(32)
    read_token = secrets.token_urlsafe(32)
    port = _free_port()
    app = build_app(store, token=token, read_token=read_token, host="127.0.0.1", port=port)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 10
    while True:
        try:
            if httpx2.get(f"{base}/healthz").status_code == 200:
                break
        except httpx2.TransportError:
            pass
        if time.monotonic() > deadline:
            raise RuntimeError("server did not start")
        time.sleep(0.05)
    yield {"base": base, "url": f"{base}/mcp", "token": token, "read_token": read_token, "store": store}
    server.should_exit = True
    thread.join(timeout=10)
