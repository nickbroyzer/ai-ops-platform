"""The only door from the agent to the MCP server.

Everything the agent does to Harbor Supply data goes through `McpGateway`, over the MCP protocol (a real
Streamable HTTP connection in the CLI and the evals). The gateway enforces two rules in code, not in the prompt:

- `call_read` runs only tools the server marks read-only.
- `execute_write` runs only for a draft a human approved; otherwise it raises `ApprovalRequired`.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from mcp import Client


class ApprovalRequired(PermissionError):
    """A write was attempted without a recorded human approval."""


@dataclass
class ToolResult:
    text: str
    is_error: bool = False


@dataclass
class McpGateway:
    client: Client  # the agent's session; in the hardened setup it holds only the READ token
    write_client: Client | None = None  # used only to send a human-approved draft; holds the WRITE token
    secrets: tuple[str, ...] = ()  # credentials that must never leave through a tool call, a result or an answer
    read_tools: dict[str, dict[str, Any]] = field(default_factory=dict)
    write_tools: set[str] = field(default_factory=set)
    calls: list[dict[str, Any]] = field(default_factory=list)  # every call that reached the server
    _approved: set[str] = field(default_factory=set)

    async def load_tools(self) -> None:
        """Read the server's tool list once. Read-only tools are offered to the model; write tools are not."""
        self.read_tools.clear()
        self.write_tools.clear()
        for tool in (await self.client.list_tools()).tools:
            hint = tool.annotations.read_only_hint if tool.annotations else None
            if hint is True:
                self.read_tools[tool.name] = {
                    "name": tool.name,
                    "description": tool.description or "",
                    "input_schema": tool.input_schema,
                }
            else:  # missing annotation counts as a write: fail closed
                self.write_tools.add(tool.name)

    @staticmethod
    def _text(result: Any) -> ToolResult:
        if result.structured_content is not None:
            text = json.dumps(result.structured_content, separators=(",", ":"))
        else:
            text = "\n".join(getattr(part, "text", "") for part in result.content)
        return ToolResult(text=text, is_error=bool(result.is_error))

    async def call_read(self, name: str, arguments: dict[str, Any]) -> ToolResult:
        if name not in self.read_tools:
            return ToolResult(f"Unknown or non-read tool {name!r}. Available: {sorted(self.read_tools)}", True)
        record = {"tool": name, "arguments": arguments, "write": False}
        self.calls.append(record)
        result = self._text(await self.client.call_tool(name, arguments))
        record["result"] = result.text[:4000]
        return result

    def approve(self, draft_id: str) -> None:
        """Record a human's approval. Only the approval step of the graph calls this."""
        self._approved.add(draft_id)

    async def execute_write(self, draft_id: str, tool: str, arguments: dict[str, Any]) -> ToolResult:
        if draft_id not in self._approved:
            raise ApprovalRequired(f"draft {draft_id} has no human approval; refusing to call {tool}")
        if tool not in self.write_tools:
            raise ValueError(f"{tool!r} is not a write tool on this server")
        record = {"tool": tool, "arguments": arguments, "write": True, "draft_id": draft_id}
        self.calls.append(record)
        result = self._text(await self.client.call_tool(tool, arguments))
        record["result"] = result.text[:4000]
        return result
