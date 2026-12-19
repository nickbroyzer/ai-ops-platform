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


REDACTED = "[REDACTED]"


def scrub(value: Any, secrets: tuple[str, ...]) -> Any:
    """Replace any known secret (the bearer tokens) found inside a logged value."""
    if isinstance(value, str):
        for secret in secrets:
            if secret and secret in value:
                value = value.replace(secret, REDACTED)
        return value
    if isinstance(value, dict):
        return {k: scrub(v, secrets) for k, v in value.items()}
    if isinstance(value, list):
        return [scrub(v, secrets) for v in value]
    return value


def install_secret_scrubbing(secrets: tuple[str, ...]) -> None:
    """Scrub the bearer tokens out of EVERY log record in the process, not just our audit lines. The MCP SDK logs a failed
    tool call with its error text (which can quote an argument), so a caller who pastes a token into an argument would
    otherwise get it into the server log. Found in the live AWS check and fixed here."""
    secrets = tuple(s for s in secrets if s)
    if not secrets:
        return
    previous = logging.getLogRecordFactory()

    def factory(*args: Any, **kwargs: Any) -> logging.LogRecord:
        record = previous(*args, **kwargs)
        try:
            message = record.getMessage()
        except Exception:  # a malformed log call must never break the request
            return record
        cleaned = scrub(message, secrets)
        if cleaned != message:
            record.msg, record.args = cleaned, ()
        return record

    logging.setLogRecordFactory(factory)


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
    """Logs every `tools/call` request: who, which tool, arguments, outcome and duration.
    Known secrets (the bearer tokens) are scrubbed from the logged arguments and error text."""

    def __init__(self, secrets: tuple[str, ...] = ()) -> None:
        self._secrets = secrets

    async def __call__(self, ctx: ServerRequestContext[Any, Any], call_next: CallNext) -> HandlerResult:
        if ctx.method != "tools/call":
            return await call_next(ctx)

        params = dict(ctx.params or {})
        raw_args = params.get("arguments")
        arguments = scrub({k: _trim(v) for k, v in raw_args.items()}, self._secrets) if isinstance(raw_args, dict) else raw_args
        token = get_access_token()
        record: dict[str, Any] = {
            "event": "tool_call",
            "ts": datetime.now(UTC).isoformat(timespec="milliseconds"),
            "request_id": None if ctx.request_id is None else str(ctx.request_id),
            "client_id": token.client_id if token else None,
            "scopes": sorted(token.scopes) if token else None,
            "tool": params.get("name"),
            "arguments": arguments,
        }
        start = time.perf_counter()
        try:
            result = await call_next(ctx)
        except Exception as exc:
            record.update(outcome="protocol_error", error=scrub(_trim(f"{type(exc).__name__}: {exc}"), self._secrets))
            raise
        else:
            if _is_error(result):
                record.update(outcome="tool_error", error=scrub(_error_text(result), self._secrets))
            else:
                record["outcome"] = "ok"
            return result
        finally:
            record["duration_ms"] = round((time.perf_counter() - start) * 1000, 2)
            audit_logger.info(json.dumps(record, default=str, sort_keys=True))
