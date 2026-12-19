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
from harbor_mcp.store import DEFAULT_DATA_PATH, HarborStore


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def store() -> HarborStore:
    """A fresh store per test, with a fixed 'today' so new tickets are predictable."""
    with open(DEFAULT_DATA_PATH, encoding="utf-8") as fh:
        return HarborStore(json.load(fh), today=date(2026, 12, 18))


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
    port = _free_port()
    app = build_app(store, token=token, host="127.0.0.1", port=port)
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
    yield {"base": base, "url": f"{base}/mcp", "token": token, "store": store}
    server.should_exit = True
    thread.join(timeout=10)
