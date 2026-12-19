"""Chat models for the agent: the real Claude model, and a scripted stand-in for tests and the free CI evals."""

from __future__ import annotations

import os
import sys
from collections.abc import Callable
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult

DEFAULT_MODEL = "claude-haiku-5-5"


def build_claude(model: str | None = None) -> BaseChatModel:
    """The real model. The key is read from ANTHROPIC_API_KEY by the SDK and is never printed or logged here."""
    if not os.environ.get("ANTHROPIC_API_KEY"):
        sys.exit("ANTHROPIC_API_KEY is not set. Run with it in the environment (for example through Doppler).")
    from langchain_anthropic import ChatAnthropic

    # Claude 5.5 models reject a non-default temperature (HTTP 400), so none is sent. Thinking is kept off: the agent needs
    # tool choice and a short answer, and this keeps cost and message history simple (D30). Sonnet 5.5 rejects
    # {"type": "disabled"} and wants {"type": "between_tools"} instead; Haiku 5.5 accepts "disabled".
    name = model or os.environ.get("HARBOR_AGENT_MODEL", DEFAULT_MODEL)
    thinking = {"type": "between_tools"} if name.startswith("claude-sonnet-5-5") else {"type": "disabled"}
    return ChatAnthropic(model=name, max_tokens=1024, thinking=thinking)


class ScriptedModel(BaseChatModel):
    """A fake chat model: `policy(messages)` returns the next AIMessage. No network, no key, no cost."""

    policy: Any

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def bind_tools(self, tools: Any, **kwargs: Any) -> ScriptedModel:  # tools are ignored: the policy decides
        return self

    def _generate(self, messages: list[BaseMessage], stop: list[str] | None = None, run_manager: Any = None, **kwargs: Any) -> ChatResult:
        message: AIMessage = self.policy(messages)
        return ChatResult(generations=[ChatGeneration(message=message)])


def scripted(policy: Callable[[list[BaseMessage]], AIMessage]) -> ScriptedModel:
    return ScriptedModel(policy=policy)
