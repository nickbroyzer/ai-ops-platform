"""Audit log: one JSON line for every MCP tool call, success or failure."""

from __future__ import annotations

import json
import logging
import time
from datetime import UTC, datetime
from typing import Any

from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.context import CallNext, HandlerResult, ServerMiddleware, ServerRequestContext

AUDIT_LOGGER_NAME = "harbor_mcp.audit"
audit_logger = logging.getLogger(AUDIT_LOGGER_NAME)

MAX_LOGGED_VALUE_CHARS = 500


def _trim(value: Any) -> Any:
    if isinstance(value, str) and len(value) > MAX_LOGGED_VALUE_CHARS:
        return value[:MAX_LOGGED_VALUE_CHARS] + "...[truncated]"
    return value


def _is_error(result: HandlerResult) -> bool:
    if result is None:
        return False
    if isinstance(result, dict):
        return bool(result.get("isError") or result.get("is_error"))
    return bool(getattr(result, "is_error", False))


def _error_text(result: HandlerResult) -> str | None:
    content = result.get("content") if isinstance(result, dict) else getattr(result, "content", None)
    for block in content or []:
        text = block.get("text") if isinstance(block, dict) else getattr(block, "text", None)
        if text:
            return _trim(text)
    return None


class ToolCallAuditMiddleware(ServerMiddleware[Any]):
    """Logs every `tools/call` request: who, which tool, arguments, outcome and duration."""

    async def __call__(self, ctx: ServerRequestContext[Any, Any], call_next: CallNext) -> HandlerResult:
        if ctx.method != "tools/call":
            return await call_next(ctx)

        params = dict(ctx.params or {})
        raw_args = params.get("arguments")
        arguments = {k: _trim(v) for k, v in raw_args.items()} if isinstance(raw_args, dict) else raw_args
        token = get_access_token()
        record: dict[str, Any] = {
            "event": "tool_call",
            "ts": datetime.now(UTC).isoformat(timespec="milliseconds"),
            "request_id": None if ctx.request_id is None else str(ctx.request_id),
            "client_id": token.client_id if token else None,
            "tool": params.get("name"),
            "arguments": arguments,
        }
        start = time.perf_counter()
        try:
            result = await call_next(ctx)
        except Exception as exc:
            record.update(outcome="protocol_error", error=_trim(f"{type(exc).__name__}: {exc}"))
            raise
        else:
            if _is_error(result):
                record.update(outcome="tool_error", error=_error_text(result))
            else:
                record["outcome"] = "ok"
            return result
        finally:
            record["duration_ms"] = round((time.perf_counter() - start) * 1000, 2)
            audit_logger.info(json.dumps(record, default=str, sort_keys=True))
