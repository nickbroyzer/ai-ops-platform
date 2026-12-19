"""Static bearer-token auth for the Harbor Supply MCP server.

The token comes from the HARBOR_MCP_TOKEN environment variable (later: SSM Parameter Store).
It plugs into the MCP SDK's own TokenVerifier hook, so the SDK's bearer middleware
returns 401 for a missing or wrong token before any MCP message is handled.
"""

from __future__ import annotations

import hmac

from mcp.server.auth.provider import AccessToken

MIN_TOKEN_LENGTH = 24
CLIENT_ID = "harbor-ops-client"


class StaticTokenVerifier:
    def __init__(self, expected_token: str, client_id: str = CLIENT_ID) -> None:
        if len(expected_token) < MIN_TOKEN_LENGTH:
            raise ValueError(f"HARBOR_MCP_TOKEN must be at least {MIN_TOKEN_LENGTH} characters")
        self._expected = expected_token.encode()
        self._client_id = client_id

    async def verify_token(self, token: str) -> AccessToken | None:
        if hmac.compare_digest(token.encode(), self._expected):
            return AccessToken(token=token, client_id=self._client_id, scopes=[])
        return None
