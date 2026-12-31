from __future__ import annotations

import json
import logging
from typing import Any

from openai import AsyncOpenAI

from rag_ops.providers.base import LLMMessage, LLMResponse, TokenUsage, ToolCall

logger = logging.getLogger(__name__)


def _serialize_message(msg: LLMMessage) -> dict[str, Any]:
    data: dict[str, Any] = {"role": msg.role}
    if msg.role == "assistant":
        data["content"] = msg.content or ""
        if msg.tool_calls:
            data["tool_calls"] = [
                {
                    "id": tc.id,
                    "type": "function",
                    "function": {
                        "name": tc.name,
                        "arguments": json.dumps(tc.arguments, ensure_ascii=False),
                    },
                }
                for tc in msg.tool_calls
            ]
    elif msg.role == "tool":
        data["content"] = msg.content or "{}"
        if msg.tool_call_id:
            data["tool_call_id"] = msg.tool_call_id
        if msg.name:
            data["name"] = msg.name
    else:
        data["content"] = msg.content or ""
    return data


class OpenAICompatLLMProvider:
    """Works with OpenRouter, OpenAI, DeepSeek, and local Ollama."""

    def __init__(
        self,
        *,
        mode: str,
        model: str,
        base_url: str,
        api_key: str,
        timeout: float = 30.0,
        max_retries: int = 2,
    ) -> None:
        self.mode = mode
        self.model = model
        self._client = AsyncOpenAI(
            base_url=base_url,
            api_key=api_key or "ollama",
            timeout=timeout,
            max_retries=max_retries,
        )

    async def chat_with_tools(
        self,
        messages: list[LLMMessage],
        tools: list[dict[str, Any]],
    ) -> LLMResponse:
        serialized = [_serialize_message(m) for m in messages]
        kwargs: dict[str, Any] = {
            "model": self.model,
            "messages": serialized,
            "temperature": 0.1,
        }
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = "auto"

        response = await self._client.chat.completions.create(**kwargs)
        choice = response.choices[0]
        msg = choice.message

        parsed_calls: list[ToolCall] = []
        for raw_tc in msg.tool_calls or []:
            if raw_tc.type != "function":
                continue
            raw_args = raw_tc.function.arguments or "{}"
            try:
                args = json.loads(raw_args)
                if not isinstance(args, dict):
                    raise ValueError("Tool call arguments must be a JSON object")
            except (json.JSONDecodeError, ValueError) as exc:
                logger.warning(
                    "Invalid JSON arguments for tool %s: %s",
                    raw_tc.function.name,
                    type(exc).__name__,
                )
                args = {"_raw_arguments_error": str(exc)}
            parsed_calls.append(
                ToolCall(
                    id=raw_tc.id,
                    name=raw_tc.function.name,
                    arguments=args,
                )
            )

        usage = TokenUsage()
        if response.usage is not None:
            usage = TokenUsage(
                prompt_tokens=int(response.usage.prompt_tokens or 0),
                completion_tokens=int(response.usage.completion_tokens or 0),
            )

        return LLMResponse(
            content=msg.content,
            tool_calls=parsed_calls,
            usage=usage,
            model=response.model or self.model,
            finish_reason=choice.finish_reason or "stop",
        )
