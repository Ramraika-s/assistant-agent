"""Local-only OpenAI-compatible async HTTP client for llama-swap / llama-server."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import httpx

from assistant_agent.config import ModelProfile, default_model_profiles

VISION_TIMEOUT_SECONDS = 180.0


class LocalLLMUnavailableError(RuntimeError):
    """Raised when local inference on 127.0.0.1 is unreachable, times out, or errors."""


@dataclass(frozen=True, slots=True)
class LLMToolCall:
    """Normalized tool call returned by local OpenAI-compatible inference."""

    id: str
    name: str
    arguments_raw: str


@dataclass(frozen=True, slots=True)
class LLMResponse:
    """Normalized chat completion response from local inference."""

    content: str
    reasoning_content: str | None
    tool_calls: tuple[LLMToolCall, ...]
    model: str | None
    usage: dict[str, Any]


class LocalLLMClient:
    """Async client targeting strictly the configured loopback llm_base_url."""

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:8080/v1",
        *,
        timeout: float = 300.0,
        health_timeout: float = 3.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.health_timeout = health_timeout
        self._client = httpx.AsyncClient(
            base_url=self.base_url,
            timeout=httpx.Timeout(timeout),
            transport=transport,
        )

    async def aclose(self) -> None:
        """Close the underlying httpx AsyncClient."""
        await self._client.aclose()

    @staticmethod
    def build_payload(
        profile: ModelProfile,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        max_tokens: int = 2048,
    ) -> dict[str, Any]:
        """Build the exact Phase 1 verified OpenAI-compatible payload for llama-swap."""
        payload: dict[str, Any] = {
            "model": profile.model,
            "messages": messages,
            "temperature": profile.temperature,
            "top_p": profile.top_p,
            "top_k": profile.top_k,
            "min_p": profile.min_p,
            "repeat_penalty": profile.repeat_penalty,
            "presence_penalty": profile.presence_penalty,
            "max_tokens": max_tokens,
        }
        if tools:
            payload["tools"] = tools
        if profile.reasoning_effort is not None:
            payload["reasoning_effort"] = profile.reasoning_effort
        if profile.enable_thinking is not None:
            payload["chat_template_kwargs"] = {"enable_thinking": profile.enable_thinking}
        return payload

    async def health_check(self) -> bool:
        """Return True if local inference /models responds HTTP 200 within health_timeout."""
        try:
            resp = await self._client.get("/models", timeout=self.health_timeout)
        except httpx.HTTPError:
            return False
        return resp.status_code == 200

    async def chat_completion(
        self,
        profile: ModelProfile,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        max_tokens: int = 2048,
    ) -> LLMResponse:
        """Execute a chat completion against local inference with zero cloud fallback."""
        payload = self.build_payload(
            profile,
            messages,
            tools=tools,
            max_tokens=max_tokens,
        )
        try:
            resp = await self._client.post("/chat/completions", json=payload)
        except httpx.TimeoutException as exc:
            raise LocalLLMUnavailableError(
                f"Local LLM request timed out at {self.base_url}/chat/completions: {exc}"
            ) from exc
        except httpx.HTTPError as exc:
            raise LocalLLMUnavailableError(
                f"Local LLM unreachable at {self.base_url}/chat/completions: {exc}"
            ) from exc

        if resp.status_code != 200:
            body_preview = resp.text[:400]
            raise LocalLLMUnavailableError(
                f"Local LLM returned HTTP {resp.status_code} from "
                f"{self.base_url}/chat/completions: {body_preview}"
            )

        try:
            data = resp.json()
            choices = data.get("choices") or []
            if not choices:
                raise ValueError("Missing choices in LLM response")
            msg = choices[0].get("message") or {}
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise LocalLLMUnavailableError(f"Invalid JSON response from local LLM: {exc}") from exc

        parsed_calls: list[LLMToolCall] = []
        for idx, tc in enumerate(msg.get("tool_calls") or []):
            fn = tc.get("function") or {}
            name = fn.get("name")
            if not name:
                continue
            call_id = tc.get("id") or f"call_{idx}"
            raw_args = fn.get("arguments")
            if not isinstance(raw_args, str):
                raw_args = "{}"
            parsed_calls.append(
                LLMToolCall(id=str(call_id), name=str(name), arguments_raw=raw_args)
            )

        return LLMResponse(
            content=msg.get("content") or "",
            reasoning_content=msg.get("reasoning_content"),
            tool_calls=tuple(parsed_calls),
            model=data.get("model"),
            usage=data.get("usage") or {},
        )

    async def vision_completion(
        self,
        *,
        prompt: str,
        image_data_uri: str,
        profile: ModelProfile | None = None,
        max_tokens: int = 512,
    ) -> dict[str, Any]:
        """Execute a multimodal vision completion against local inference only."""
        resolved_profile = profile if profile is not None else default_model_profiles()["vision"]
        messages: list[dict[str, Any]] = [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": image_data_uri}},
                ],
            }
        ]
        payload = self.build_payload(
            resolved_profile,
            messages,
            tools=None,
            max_tokens=max_tokens,
        )
        try:
            resp = await self._client.post(
                "/chat/completions",
                json=payload,
                timeout=httpx.Timeout(VISION_TIMEOUT_SECONDS),
            )
        except httpx.TimeoutException as exc:
            raise LocalLLMUnavailableError(
                f"Local vision LLM request timed out at {self.base_url}/chat/completions: {exc}"
            ) from exc
        except httpx.HTTPError as exc:
            raise LocalLLMUnavailableError(
                f"Local vision LLM unreachable at {self.base_url}/chat/completions: {exc}"
            ) from exc

        if resp.status_code != 200:
            body_preview = resp.text[:400]
            raise LocalLLMUnavailableError(
                f"Local vision LLM returned HTTP {resp.status_code} from "
                f"{self.base_url}/chat/completions: {body_preview}"
            )

        try:
            data = resp.json()
            choices = data.get("choices") or []
            if not choices:
                raise ValueError("Missing choices in vision LLM response")
            msg = choices[0].get("message") or {}
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise LocalLLMUnavailableError(
                f"Invalid JSON response from local vision LLM: {exc}"
            ) from exc

        return {
            "content": msg.get("content") or "",
            "model": data.get("model") or resolved_profile.model,
            "usage": data.get("usage") or {},
        }
