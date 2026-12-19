"""Start the real Harbor MCP server on a free local port, in a thread, for the agent and the evals."""

from __future__ import annotations

import secrets
import socket
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

import httpx2
import uvicorn

from harbor_mcp.server import build_app
from harbor_mcp.store import HarborStore


@dataclass
class RunningServer:
    url: str
    token: str  # the write token
    read_token: str
    store: HarborStore


@contextmanager
def running_server(store: HarborStore) -> Iterator[RunningServer]:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    token = secrets.token_urlsafe(32)
    read_token = secrets.token_urlsafe(32)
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
            raise RuntimeError("MCP server did not start")
        time.sleep(0.02)
    try:
        yield RunningServer(url=f"{base}/mcp", token=token, read_token=read_token, store=store)
    finally:
        server.should_exit = True
        thread.join(timeout=10)
