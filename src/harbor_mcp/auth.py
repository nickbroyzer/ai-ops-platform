"""Static bearer-token auth for the Harbor Supply MCP server, with two scopes (least privilege).

- the write token (HARBOR_MCP_TOKEN) carries scopes `read` and `write`;
- the read token (HARBOR_MCP_READ_TOKEN, optional) carries only `read`.

Tokens come from environment variables (or SSM Parameter Store on AWS). They plug into the MCP SDK's own TokenVerifier
hook, so the SDK's bearer middleware returns 401 for a missing or wrong token before any MCP message is handled. The
`write` scope is then checked again inside the write tool (server.py), so a read token cannot create a ticket.
"""

from __future__ import annotations

import hmac

from mcp.server.auth.provider import AccessToken

MIN_TOKEN_LENGTH = 24
READ_SCOPE = "read"
WRITE_SCOPE = "write"
WRITE_CLIENT_ID = "harbor-ops-client"  # the original single-token client id, kept for the write token
READ_CLIENT_ID = "harbor-read-client"
CLIENT_ID = WRITE_CLIENT_ID  # backwards-compatible name


class StaticTokenVerifier:
    def __init__(self, write_token: str, read_token: str | None = None) -> None:
        for name, value in (("HARBOR_MCP_TOKEN", write_token), ("HARBOR_MCP_READ_TOKEN", read_token)):
            if value is not None and len(value) < MIN_TOKEN_LENGTH:
                raise ValueError(f"{name} must be at least {MIN_TOKEN_LENGTH} characters")
        if read_token is not None and hmac.compare_digest(read_token.encode(), write_token.encode()):
            raise ValueError("HARBOR_MCP_READ_TOKEN must differ from HARBOR_MCP_TOKEN, or the read token could write")
        self._write = write_token.encode()
        self._read = read_token.encode() if read_token is not None else None

    @property
    def secrets(self) -> tuple[str, ...]:
        """Every token this verifier accepts, so logs and outputs can be scrubbed of them."""
        return tuple(t.decode() for t in (self._write, self._read) if t is not None)

    async def verify_token(self, token: str) -> AccessToken | None:
        candidate = token.encode()
        is_write = hmac.compare_digest(candidate, self._write)
        is_read = hmac.compare_digest(candidate, self._read) if self._read is not None else False
        if is_write:
            return AccessToken(token=token, client_id=WRITE_CLIENT_ID, scopes=[READ_SCOPE, WRITE_SCOPE])
        if is_read:
            return AccessToken(token=token, client_id=READ_CLIENT_ID, scopes=[READ_SCOPE])
        return None
