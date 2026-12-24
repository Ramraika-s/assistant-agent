"""Dual cloud LLM adapters: Unified OpenAI-Compatible and Native Anthropic Messages."""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import httpx

from assistant_agent.cloud.registry import (
    DEFAULT_ANTHROPIC_VERSION,
    CloudModelRecord,
    CloudProviderRecord,
)
from assistant_agent.llm.client import (
    LLMResponse,
    LLMToolCall,
    StreamDeltaCallback,
    extract_reasoning_and_content,
    parse_openai_sse_stream,
)
from assistant_agent.memory.dlp import redact_secrets

logger = logging.getLogger(__name__)

DEFAULT_CLOUD_READ_TIMEOUT_SECONDS = 300.0
DEFAULT_CLOUD_TIMEOUT_SECONDS = DEFAULT_CLOUD_READ_TIMEOUT_SECONDS
DEFAULT_PROBE_TIMEOUT_SECONDS = 20.0


def build_cloud_streaming_timeout(
    read_timeout: float = DEFAULT_CLOUD_READ_TIMEOUT_SECONDS,
) -> httpx.Timeout:
    """Build cloud streaming timeout with 300s+ idle read window and no total wall-clock cap."""
    return httpx.Timeout(
        connect=30.0,
        read=max(DEFAULT_CLOUD_READ_TIMEOUT_SECONDS, float(read_timeout)),
        write=60.0,
        pool=30.0,
    )


_HARD_ERROR_STATUS_CODES = frozenset({400, 401, 402, 403, 404, 422})
_EFFORT_CLOUD_PRESETS = frozenset({"openai", "openrouter", "gemini", "anthropic"})
_EFFORT_MODEL_MARKERS = ("gpt-5", "gpt-oss", "/o1", "/o3", "/o4", "o1-", "o3-", "o4-", "claude")
_XHIGH_MODEL_MARKERS = (
    "gpt-5.2",
    "gpt-5.3",
    "gpt-5.4",
    "codex",
    "o3-pro",
    "claude-opus-4-6",
    "claude-sonnet-4-6",
)
_ANTHROPIC_THINKING_BUDGETS: dict[str, int] = {
    "low": 2048,
    "medium": 4096,
    "on": 4096,
    "high": 8192,
    "xhigh": 16384,
}
_REASONING_PARAM_TOKENS = (
    "reasoning_effort",
    "reasoning",
    "thinking",
    "budget_tokens",
    "chat_template_kwargs",
)
_UNSUPPORTED_PARAM_CUES = (
    "unsupported",
    "not supported",
    "unknown",
    "unrecognized",
    "invalid",
    "extra",
    "unexpected",
    "not allowed",
    "does not support",
    "cannot use",
    "must be one of",
    "allowed values",
)


def _is_unsupported_reasoning_param_error(status_code: int, body_text: str) -> bool:
    """Return True if an upstream 400/422 explicitly rejects a reasoning/thinking parameter."""
    if status_code not in {400, 422}:
        return False
    lowered = (body_text or "").lower()
    if not lowered:
        return False
    has_param = any(tok in lowered for tok in _REASONING_PARAM_TOKENS)
    has_cue = any(cue in lowered for cue in _UNSUPPORTED_PARAM_CUES)
    return has_param and has_cue


def resolve_cloud_thinking_config(
    provider: CloudProviderRecord,
    model: CloudModelRecord,
) -> dict[str, Any]:
    """Return provider/model-aware thinking UI & payload config for a cloud model."""
    if not model.supports_reasoning:
        return {
            "thinking_mode": "none",
            "thinking_options": [],
            "default_thinking": None,
            "supports_reasoning_effort": False,
            "reasoning_efforts": [],
            "supported_reasoning_efforts": [],
            "default_reasoning_effort": None,
        }
    model_lower = (model.model_id or "").lower()
    is_effort = (
        provider.adapter == "anthropic"
        or provider.preset in _EFFORT_CLOUD_PRESETS
        or any(marker in model_lower for marker in _EFFORT_MODEL_MARKERS)
    )
    if is_effort:
        supports_xhigh = provider.adapter == "anthropic" or any(
            marker in model_lower for marker in _XHIGH_MODEL_MARKERS
        )
        supported_efforts = (
            ["low", "medium", "high", "xhigh"] if supports_xhigh else ["low", "medium", "high"]
        )
        return {
            "thinking_mode": "effort",
            "thinking_options": ["low", "medium", "high"],
            "default_thinking": "medium",
            "supports_reasoning_effort": True,
            "reasoning_efforts": ["low", "medium", "high"],
            "supported_reasoning_efforts": supported_efforts,
            "default_reasoning_effort": "medium",
        }
    return {
        "thinking_mode": "toggle",
        "thinking_options": ["off", "on"],
        "default_thinking": "on",
        "supports_reasoning_effort": False,
        "reasoning_efforts": [],
        "supported_reasoning_efforts": [],
        "default_reasoning_effort": None,
    }


def _sanitize_error_text(
    raw_text: str, *, extra_secrets: Sequence[str] = (), limit: int = 400
) -> str:
    cleaned = re.sub(r"[\x00-\x1f\x7f]+", " ", raw_text or "").strip()
    scrubbed = redact_secrets(cleaned, extra_secrets=extra_secrets)
    if len(scrubbed) <= limit:
        return scrubbed
    return scrubbed[: limit - 3] + "..."


def _parse_retry_after(headers: Mapping[str, str]) -> float | None:
    raw = headers.get("retry-after") or headers.get("Retry-After")
    if not raw:
        return None
    try:
        val = float(raw.strip())
    except ValueError:
        return None
    return max(1.0, val) if val > 0 else None


class CloudAdapterError(RuntimeError):
    """Structured upstream cloud HTTP/transport/parse failure for circuit-breaker routing."""

    def __init__(
        self,
        detail: str,
        *,
        provider_id: str,
        model_slug: str,
        status_code: int | None = None,
        retry_after_seconds: float | None = None,
        retryable: bool = False,
        hard_error: bool = False,
        rate_limited: bool = False,
    ) -> None:
        super().__init__(detail)
        self.detail = detail
        self.provider_id = provider_id
        self.model_slug = model_slug
        self.status_code = status_code
        self.retry_after_seconds = retry_after_seconds
        self.retryable = retryable
        self.hard_error = hard_error
        self.rate_limited = rate_limited


@dataclass(frozen=True, slots=True)
class CloudProbeResult:
    """Outcome of a lightweight connectivity probe against a configured cloud model."""

    ok: bool
    status_code: int | None
    latency_ms: int
    error: str | None = None
    retry_after_seconds: float | None = None
    rate_limited: bool = False
    hard_error: bool = False
    retryable: bool = False


def _classify_http_error(
    status_code: int,
    body_text: str,
    headers: Mapping[str, str],
    *,
    provider: CloudProviderRecord,
    model: CloudModelRecord,
    api_key: str | None = None,
) -> CloudAdapterError:
    extra = [k.api_key for k in provider.api_keys if k.api_key]
    if api_key:
        extra.append(api_key)
    preview = _sanitize_error_text(body_text, extra_secrets=extra)
    detail = f"{provider.name} ({model.model_id}) returned HTTP {status_code}: {preview}"
    if status_code == 429:
        return CloudAdapterError(
            detail,
            provider_id=provider.id,
            model_slug=model.id,
            status_code=429,
            retry_after_seconds=_parse_retry_after(headers) or 60.0,
            retryable=False,
            hard_error=False,
            rate_limited=True,
        )
    if status_code in _HARD_ERROR_STATUS_CODES:
        return CloudAdapterError(
            detail,
            provider_id=provider.id,
            model_slug=model.id,
            status_code=status_code,
            retryable=False,
            hard_error=True,
            rate_limited=False,
        )
    if status_code >= 500 or status_code == 408:
        return CloudAdapterError(
            detail,
            provider_id=provider.id,
            model_slug=model.id,
            status_code=status_code,
            retryable=True,
            hard_error=False,
            rate_limited=False,
        )
    return CloudAdapterError(
        detail,
        provider_id=provider.id,
        model_slug=model.id,
        status_code=status_code,
        retryable=False,
        hard_error=True,
        rate_limited=False,
    )


class OpenAICompatibleAdapter:
    """Adapter for OpenAI-compatible /chat/completions providers (NIM, OpenRouter, Gemini, etc)."""

    def __init__(
        self,
        *,
        timeout: float = DEFAULT_CLOUD_TIMEOUT_SECONDS,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.timeout = timeout
        self.transport = transport

    def _build_headers(
        self,
        provider: CloudProviderRecord,
        *,
        api_key: str | None = None,
    ) -> dict[str, str]:
        headers: dict[str, str] = {}
        for k, v in provider.extra_headers.items():
            if k.lower() not in {"authorization", "content-type"}:
                headers[k] = v
        resolved_key = (api_key if api_key is not None else provider.api_key).strip()
        headers["Authorization"] = f"Bearer {resolved_key}"
        headers["Content-Type"] = "application/json"
        return headers

    @staticmethod
    def build_payload(
        model: CloudModelRecord,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        max_tokens: int | None = None,
        reasoning_effort: str | None = None,
        provider: CloudProviderRecord | None = None,
    ) -> dict[str, Any]:
        """Build a clean OpenAI-compatible chat completions request payload.

        Omits temperature, top_p, and top_k unless explicitly configured on the model.
        Forwards reasoning_effort / chat_template_kwargs.enable_thinking only when
        supported by the model and provider.
        """
        resolved_max = (
            min(max_tokens, model.max_output_tokens)
            if max_tokens is not None
            else model.max_output_tokens
        )
        payload: dict[str, Any] = {
            "model": model.model_id,
            "messages": messages,
            "max_tokens": max(1, int(resolved_max)),
        }
        if model.temperature is not None:
            payload["temperature"] = float(model.temperature)
        if model.top_p is not None:
            payload["top_p"] = float(model.top_p)
        if model.top_k is not None:
            payload["top_k"] = int(model.top_k)
        if tools and model.supports_tools:
            payload["tools"] = tools
        if model.supports_reasoning and reasoning_effort is not None:
            if reasoning_effort in {"off", "on"}:
                payload["chat_template_kwargs"] = {"enable_thinking": reasoning_effort == "on"}
            elif reasoning_effort in {"low", "medium", "high", "xhigh"}:
                thinking_cfg = (
                    resolve_cloud_thinking_config(provider, model) if provider is not None else None
                )
                if thinking_cfg is None or thinking_cfg["thinking_mode"] == "effort":
                    supported_list = (
                        list(thinking_cfg.get("supported_reasoning_efforts", ()))
                        if thinking_cfg is not None
                        else ["low", "medium", "high"]
                    )
                    effective_effort = reasoning_effort
                    if effective_effort == "xhigh" and "xhigh" not in supported_list:
                        effective_effort = "high"
                    if effective_effort in supported_list:
                        payload["reasoning_effort"] = effective_effort
        return payload

    @staticmethod
    def _parse_nonstream_response(
        data: Mapping[str, Any],
        msg: Mapping[str, Any],
        model: CloudModelRecord,
    ) -> LLMResponse:
        parsed_calls: list[LLMToolCall] = []
        for idx, tc in enumerate(msg.get("tool_calls") or []):
            fn = tc.get("function") or {}
            name = fn.get("name")
            if not name:
                continue
            call_id = tc.get("id") or f"call_{idx}"
            raw_args = fn.get("arguments")
            if not isinstance(raw_args, str):
                raw_args = json.dumps(raw_args) if isinstance(raw_args, Mapping) else "{}"
            parsed_calls.append(
                LLMToolCall(id=str(call_id), name=str(name), arguments_raw=raw_args)
            )

        content, reasoning_content = extract_reasoning_and_content(msg)
        raw_usage = data.get("usage")
        usage = dict(raw_usage) if isinstance(raw_usage, dict) else {}
        prompt_tokens = int(usage.get("prompt_tokens") or 0)
        completion_tokens = int(usage.get("completion_tokens") or 0)
        total_tokens = int(usage.get("total_tokens") or (prompt_tokens + completion_tokens))
        return LLMResponse(
            content=content,
            reasoning_content=reasoning_content,
            tool_calls=tuple(parsed_calls),
            model=str(data.get("model") or model.model_id),
            usage=usage,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
        )

    async def chat_completion(
        self,
        provider: CloudProviderRecord,
        model: CloudModelRecord,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        max_tokens: int | None = None,
        api_key: str | None = None,
        reasoning_effort: str | None = None,
        on_delta: StreamDeltaCallback | None = None,
    ) -> LLMResponse:
        """Send chat completion request to {base_url}/chat/completions and parse response."""
        url = f"{provider.base_url.rstrip('/')}/chat/completions"
        headers = self._build_headers(provider, api_key=api_key)
        payload = self.build_payload(
            model,
            messages,
            tools=tools,
            max_tokens=max_tokens,
            reasoning_effort=reasoning_effort,
            provider=provider,
        )

        async with httpx.AsyncClient(
            timeout=build_cloud_streaming_timeout(self.timeout),
            transport=self.transport,
        ) as client:
            if on_delta is not None:
                payload["stream"] = True
                for attempt in (1, 2):
                    try:
                        async with client.stream(
                            "POST", url, headers=headers, json=payload
                        ) as resp:
                            if resp.status_code != 200:
                                raw_err = (await resp.aread()).decode("utf-8", errors="replace")
                                has_reasoning_params = (
                                    "reasoning_effort" in payload
                                    or "chat_template_kwargs" in payload
                                )
                                if (
                                    attempt == 1
                                    and has_reasoning_params
                                    and _is_unsupported_reasoning_param_error(
                                        resp.status_code, raw_err
                                    )
                                ):
                                    logger.warning(
                                        "Cloud model %s (%s) rejected reasoning parameter with "
                                        "HTTP %d; retrying once without reasoning fields.",
                                        provider.name,
                                        model.model_id,
                                        resp.status_code,
                                    )
                                    payload.pop("reasoning_effort", None)
                                    payload.pop("chat_template_kwargs", None)
                                    continue
                                raise _classify_http_error(
                                    resp.status_code,
                                    raw_err,
                                    resp.headers,
                                    provider=provider,
                                    model=model,
                                    api_key=api_key,
                                )
                            ctype = (resp.headers.get("content-type") or "").lower()
                            if "application/json" in ctype:
                                raw_body = await resp.aread()
                                try:
                                    data = json.loads(raw_body.decode("utf-8", errors="replace"))
                                    choices = data.get("choices") or []
                                    if not choices:
                                        raise ValueError(
                                            "Missing choices in OpenAI-compatible response"
                                        )
                                    msg = choices[0].get("message") or {}
                                except (ValueError, KeyError, IndexError, TypeError) as exc:
                                    raise CloudAdapterError(
                                        f"Invalid JSON response from {provider.name} "
                                        f"({model.model_id}): {exc}",
                                        provider_id=provider.id,
                                        model_slug=model.id,
                                        status_code=resp.status_code,
                                        retryable=True,
                                    ) from exc
                                parsed = self._parse_nonstream_response(data, msg, model)
                                if parsed.reasoning_content:
                                    await on_delta("reasoning", parsed.reasoning_content)
                                if parsed.content:
                                    await on_delta("content", parsed.content)
                                return parsed
                            return await parse_openai_sse_stream(
                                resp,
                                on_delta=on_delta,
                                default_model=model.model_id,
                            )
                    except httpx.TimeoutException as exc:
                        raise CloudAdapterError(
                            f"{provider.name} ({model.model_id}) timed out: {exc}",
                            provider_id=provider.id,
                            model_slug=model.id,
                            retryable=True,
                        ) from exc
                    except httpx.HTTPError as exc:
                        raise CloudAdapterError(
                            f"{provider.name} ({model.model_id}) network error: {exc}",
                            provider_id=provider.id,
                            model_slug=model.id,
                            retryable=True,
                        ) from exc

            resp_ns: httpx.Response | None = None
            for attempt in (1, 2):
                try:
                    resp_ns = await client.post(url, headers=headers, json=payload)
                except httpx.TimeoutException as exc:
                    raise CloudAdapterError(
                        f"{provider.name} ({model.model_id}) timed out: {exc}",
                        provider_id=provider.id,
                        model_slug=model.id,
                        retryable=True,
                    ) from exc
                except httpx.HTTPError as exc:
                    raise CloudAdapterError(
                        f"{provider.name} ({model.model_id}) network error: {exc}",
                        provider_id=provider.id,
                        model_slug=model.id,
                        retryable=True,
                    ) from exc
                has_reasoning_params = (
                    "reasoning_effort" in payload or "chat_template_kwargs" in payload
                )
                if (
                    attempt == 1
                    and resp_ns.status_code != 200
                    and has_reasoning_params
                    and _is_unsupported_reasoning_param_error(resp_ns.status_code, resp_ns.text)
                ):
                    logger.warning(
                        "Cloud model %s (%s) rejected reasoning parameter with HTTP %d; "
                        "retrying once without reasoning fields.",
                        provider.name,
                        model.model_id,
                        resp_ns.status_code,
                    )
                    payload.pop("reasoning_effort", None)
                    payload.pop("chat_template_kwargs", None)
                    continue
                break

        assert resp_ns is not None
        if resp_ns.status_code != 200:
            raise _classify_http_error(
                resp_ns.status_code,
                resp_ns.text,
                resp_ns.headers,
                provider=provider,
                model=model,
                api_key=api_key,
            )

        try:
            data = resp_ns.json()
            choices = data.get("choices") or []
            if not choices:
                raise ValueError("Missing choices in OpenAI-compatible response")
            msg = choices[0].get("message") or {}
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise CloudAdapterError(
                f"Invalid JSON response from {provider.name} ({model.model_id}): {exc}",
                provider_id=provider.id,
                model_slug=model.id,
                status_code=resp_ns.status_code,
                retryable=True,
            ) from exc

        return self._parse_nonstream_response(data, msg, model)

    async def test_model(
        self,
        provider: CloudProviderRecord,
        model: CloudModelRecord,
        *,
        api_key: str | None = None,
    ) -> CloudProbeResult:
        """Execute a lightweight max_tokens=16 connectivity probe."""
        t0 = time.perf_counter()
        url = f"{provider.base_url.rstrip('/')}/chat/completions"
        headers = self._build_headers(provider, api_key=api_key)
        payload = {
            "model": model.model_id,
            "messages": [{"role": "user", "content": "Reply with OK."}],
            "max_tokens": 16,
        }
        try:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(DEFAULT_PROBE_TIMEOUT_SECONDS),
                transport=self.transport,
            ) as client:
                resp = await client.post(url, headers=headers, json=payload)
        except httpx.TimeoutException as exc:
            elapsed = int((time.perf_counter() - t0) * 1000)
            return CloudProbeResult(
                ok=False,
                status_code=None,
                latency_ms=elapsed,
                error=f"Request timed out: {exc}",
                retryable=True,
            )
        except httpx.HTTPError as exc:
            elapsed = int((time.perf_counter() - t0) * 1000)
            return CloudProbeResult(
                ok=False,
                status_code=None,
                latency_ms=elapsed,
                error=f"Network error: {exc}",
                retryable=True,
            )

        elapsed = int((time.perf_counter() - t0) * 1000)
        if resp.status_code == 200:
            return CloudProbeResult(ok=True, status_code=200, latency_ms=elapsed)

        err = _classify_http_error(
            resp.status_code,
            resp.text,
            resp.headers,
            provider=provider,
            model=model,
            api_key=api_key,
        )
        return CloudProbeResult(
            ok=False,
            status_code=err.status_code,
            latency_ms=elapsed,
            error=err.detail,
            retry_after_seconds=err.retry_after_seconds,
            rate_limited=err.rate_limited,
            hard_error=err.hard_error,
            retryable=err.retryable,
        )


def _translate_openai_content_to_anthropic_blocks(content: Any) -> list[dict[str, Any]]:
    if isinstance(content, str):
        return [{"type": "text", "text": content}] if content else []
    if not isinstance(content, Sequence):
        return []
    blocks: list[dict[str, Any]] = []
    for part in content:
        if not isinstance(part, Mapping):
            continue
        ptype = part.get("type")
        if ptype == "text":
            txt = str(part.get("text") or "")
            if txt:
                blocks.append({"type": "text", "text": txt})
        elif ptype == "image_url":
            url_obj = part.get("image_url")
            url_str = str(url_obj.get("url") or "") if isinstance(url_obj, Mapping) else ""
            if url_str.startswith("data:") and ";base64," in url_str:
                header, b64_data = url_str.split(";base64,", 1)
                media_type = header[len("data:") :] or "image/png"
                blocks.append(
                    {
                        "type": "image",
                        "source": {
                            "type": "base64",
                            "media_type": media_type,
                            "data": b64_data,
                        },
                    }
                )
            elif url_str:
                blocks.append({"type": "image", "source": {"type": "url", "url": url_str}})
    return blocks


def _append_anthropic_message(
    out: list[dict[str, Any]],
    role: str,
    blocks: list[dict[str, Any]],
) -> None:
    if not blocks:
        return
    if out and out[-1]["role"] == role:
        existing = out[-1]["content"]
        if isinstance(existing, str):
            existing_blocks: list[dict[str, Any]] = (
                [{"type": "text", "text": existing}] if existing else []
            )
            out[-1]["content"] = [*existing_blocks, *blocks]
        elif isinstance(existing, list):
            existing.extend(blocks)
        return
    if len(blocks) == 1 and blocks[0].get("type") == "text":
        out.append({"role": role, "content": blocks[0]["text"]})
    else:
        out.append({"role": role, "content": list(blocks)})


class AnthropicMessagesAdapter:
    """Native Anthropic Messages API adapter (compliant with 2026-10-21)."""

    def __init__(
        self,
        *,
        timeout: float = DEFAULT_CLOUD_TIMEOUT_SECONDS,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.timeout = timeout
        self.transport = transport

    def _resolve_endpoint(self, provider: CloudProviderRecord) -> str:
        base = provider.base_url.rstrip("/")
        if base.endswith("/messages"):
            return base
        return f"{base}/messages"

    def _build_headers(
        self,
        provider: CloudProviderRecord,
        *,
        api_key: str | None = None,
    ) -> dict[str, str]:
        headers: dict[str, str] = {}
        for k, v in provider.extra_headers.items():
            if k.lower() not in {"x-api-key", "anthropic-version", "content-type"}:
                headers[k] = v
        resolved_key = (api_key if api_key is not None else provider.api_key).strip()
        headers["x-api-key"] = resolved_key
        headers["anthropic-version"] = provider.anthropic_version or DEFAULT_ANTHROPIC_VERSION
        headers["content-type"] = "application/json"
        return headers

    @staticmethod
    def build_payload(
        provider: CloudProviderRecord,
        model: CloudModelRecord,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        max_tokens: int | None = None,
        reasoning_effort: str | None = None,
    ) -> dict[str, Any]:
        """Translate OpenAI-style messages & tools into a native Anthropic Messages payload.

        For anthropic_version >= '2026-10-21', omits temperature, top_p, and top_k.
        """
        system_parts: list[str] = []
        anth_messages: list[dict[str, Any]] = []

        for msg in messages:
            role = str(msg.get("role") or "user")
            if role == "system":
                raw = msg.get("content")
                if isinstance(raw, str) and raw.strip():
                    system_parts.append(raw.strip())
                continue

            if role == "user":
                blocks = _translate_openai_content_to_anthropic_blocks(msg.get("content"))
                if not blocks:
                    blocks = [{"type": "text", "text": ""}]
                _append_anthropic_message(anth_messages, "user", blocks)
                continue

            if role == "assistant":
                blocks = _translate_openai_content_to_anthropic_blocks(msg.get("content"))
                for idx, tc in enumerate(msg.get("tool_calls") or []):
                    fn = tc.get("function") or {}
                    name = fn.get("name")
                    if not name:
                        continue
                    tc_id = str(tc.get("id") or f"toolu_{idx}")
                    raw_args = fn.get("arguments")
                    parsed_input: dict[str, Any] = {}
                    if isinstance(raw_args, Mapping):
                        parsed_input = dict(raw_args)
                    elif isinstance(raw_args, str) and raw_args.strip():
                        try:
                            decoded = json.loads(raw_args)
                            if isinstance(decoded, Mapping):
                                parsed_input = dict(decoded)
                        except ValueError:
                            parsed_input = {}
                    blocks.append(
                        {
                            "type": "tool_use",
                            "id": tc_id,
                            "name": str(name),
                            "input": parsed_input,
                        }
                    )
                if not blocks:
                    blocks = [{"type": "text", "text": ""}]
                _append_anthropic_message(anth_messages, "assistant", blocks)
                continue

            if role == "tool":
                tool_use_id = str(msg.get("tool_call_id") or "")
                raw_content = msg.get("content")
                content_str = (
                    raw_content if isinstance(raw_content, str) else json.dumps(raw_content)
                )
                _append_anthropic_message(
                    anth_messages,
                    "user",
                    [
                        {
                            "type": "tool_result",
                            "tool_use_id": tool_use_id,
                            "content": content_str,
                        }
                    ],
                )

        resolved_max = max(
            1,
            int(
                min(max_tokens, model.max_output_tokens)
                if max_tokens is not None
                else model.max_output_tokens
            ),
        )
        payload: dict[str, Any] = {
            "model": model.model_id,
            "max_tokens": resolved_max,
            "messages": anth_messages,
        }
        if model.supports_reasoning and reasoning_effort in _ANTHROPIC_THINKING_BUDGETS:
            budget = _ANTHROPIC_THINKING_BUDGETS[reasoning_effort]
            max_cap = max(2048, int(model.max_output_tokens))
            if resolved_max <= budget:
                resolved_max = min(max_cap, budget + 1024)
                payload["max_tokens"] = resolved_max
            effective_budget = min(budget, max(1024, resolved_max - 512))
            if effective_budget < resolved_max:
                payload["thinking"] = {"type": "enabled", "budget_tokens": effective_budget}
        if system_parts:
            payload["system"] = "\n\n".join(system_parts)

        if tools and model.supports_tools:
            anth_tools: list[dict[str, Any]] = []
            for item in tools:
                fn = item.get("function") if isinstance(item, Mapping) else None
                if not isinstance(fn, Mapping):
                    continue
                name = fn.get("name")
                if not isinstance(name, str) or not name:
                    continue
                anth_tools.append(
                    {
                        "name": name,
                        "description": str(fn.get("description") or ""),
                        "input_schema": dict(
                            fn.get("parameters") or {"type": "object", "properties": {}}
                        ),
                    }
                )
            if anth_tools:
                payload["tools"] = anth_tools

        # 2026-10-21 compliance: explicitly ensure temperature, top_p, and top_k are omitted.
        version = (provider.anthropic_version or DEFAULT_ANTHROPIC_VERSION).strip()
        if version >= "2026-10-21":
            payload.pop("temperature", None)
            payload.pop("top_p", None)
            payload.pop("top_k", None)

        return payload

    @staticmethod
    def _parse_nonstream_response(
        data: Mapping[str, Any],
        blocks: Sequence[Any],
        model: CloudModelRecord,
    ) -> LLMResponse:
        text_parts: list[str] = []
        thinking_parts: list[str] = []
        parsed_calls: list[LLMToolCall] = []

        for idx, block in enumerate(blocks):
            if not isinstance(block, Mapping):
                continue
            btype = block.get("type")
            if btype == "text":
                txt = block.get("text")
                if isinstance(txt, str) and txt:
                    text_parts.append(txt)
            elif btype == "thinking":
                thought = block.get("thinking")
                if isinstance(thought, str) and thought.strip():
                    thinking_parts.append(thought.strip())
            elif btype == "tool_use":
                name = block.get("name")
                if not name:
                    continue
                tc_id = str(block.get("id") or f"toolu_{idx}")
                raw_input = block.get("input")
                args_json = json.dumps(raw_input) if isinstance(raw_input, Mapping) else "{}"
                parsed_calls.append(LLMToolCall(id=tc_id, name=str(name), arguments_raw=args_json))

        raw_usage = data.get("usage")
        usage = dict(raw_usage) if isinstance(raw_usage, dict) else {}
        input_tokens = int(usage.get("input_tokens") or 0)
        output_tokens = int(usage.get("output_tokens") or 0)
        total_tokens = input_tokens + output_tokens
        normalized_usage = {
            **usage,
            "prompt_tokens": input_tokens,
            "completion_tokens": output_tokens,
            "total_tokens": total_tokens,
        }
        return LLMResponse(
            content="\n".join(text_parts),
            reasoning_content="\n\n".join(thinking_parts) or None,
            tool_calls=tuple(parsed_calls),
            model=str(data.get("model") or model.model_id),
            usage=normalized_usage,
            prompt_tokens=input_tokens,
            completion_tokens=output_tokens,
            total_tokens=total_tokens,
        )

    @staticmethod
    async def _parse_sse_stream(
        resp: httpx.Response,
        *,
        on_delta: StreamDeltaCallback | None,
        default_model: str,
    ) -> LLMResponse:
        text_parts: list[str] = []
        thinking_parts: list[str] = []
        tool_blocks: dict[int, dict[str, str]] = {}
        model_name = default_model
        input_tokens = 0
        output_tokens = 0

        async for raw_line in resp.aiter_lines():
            line = raw_line.strip()
            if not line or not line.startswith("data:"):
                continue
            data_str = line[5:].strip()
            if not data_str or data_str == "[DONE]":
                continue
            try:
                ev = json.loads(data_str)
            except ValueError:
                continue
            if not isinstance(ev, Mapping):
                continue
            ev_type = ev.get("type")
            if ev_type == "message_start":
                msg = ev.get("message")
                if isinstance(msg, Mapping):
                    if isinstance(msg.get("model"), str) and msg["model"]:
                        model_name = msg["model"]
                    u = msg.get("usage")
                    if isinstance(u, Mapping):
                        input_tokens = int(u.get("input_tokens") or input_tokens)
                        output_tokens = int(u.get("output_tokens") or output_tokens)
            elif ev_type == "message_delta":
                u = ev.get("usage")
                if isinstance(u, Mapping):
                    output_tokens = int(u.get("output_tokens") or output_tokens)
            elif ev_type == "content_block_start":
                idx = ev.get("index")
                block = ev.get("content_block")
                if isinstance(idx, int) and isinstance(block, Mapping):
                    btype = block.get("type")
                    if btype == "tool_use":
                        tool_blocks[idx] = {
                            "id": str(block.get("id") or f"toolu_{idx}"),
                            "name": str(block.get("name") or ""),
                            "input": "",
                        }
                    elif btype == "thinking":
                        initial = block.get("thinking")
                        if isinstance(initial, str) and initial:
                            thinking_parts.append(initial)
                            if on_delta is not None:
                                await on_delta("reasoning", initial)
                    elif btype == "text":
                        initial = block.get("text")
                        if isinstance(initial, str) and initial:
                            text_parts.append(initial)
                            if on_delta is not None:
                                await on_delta("content", initial)
            elif ev_type == "content_block_delta":
                idx = ev.get("index")
                delta = ev.get("delta")
                if not isinstance(delta, Mapping):
                    continue
                dtype = delta.get("type")
                if dtype == "thinking_delta":
                    piece = delta.get("thinking")
                    if isinstance(piece, str) and piece:
                        thinking_parts.append(piece)
                        if on_delta is not None:
                            await on_delta("reasoning", piece)
                elif dtype == "text_delta":
                    piece = delta.get("text")
                    if isinstance(piece, str) and piece:
                        text_parts.append(piece)
                        if on_delta is not None:
                            await on_delta("content", piece)
                elif dtype == "input_json_delta" and isinstance(idx, int):
                    partial = delta.get("partial_json")
                    if isinstance(partial, str):
                        slot = tool_blocks.setdefault(
                            idx,
                            {"id": f"toolu_{idx}", "name": "", "input": ""},
                        )
                        slot["input"] += partial

        parsed_calls: list[LLMToolCall] = []
        for idx in sorted(tool_blocks):
            slot = tool_blocks[idx]
            if not slot["name"]:
                continue
            raw_in = slot["input"].strip() or "{}"
            parsed_calls.append(
                LLMToolCall(
                    id=slot["id"] or f"toolu_{idx}",
                    name=slot["name"],
                    arguments_raw=raw_in,
                )
            )
        total_tokens = input_tokens + output_tokens
        return LLMResponse(
            content="".join(text_parts),
            reasoning_content="".join(thinking_parts).strip() or None,
            tool_calls=tuple(parsed_calls),
            model=model_name,
            usage={
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "prompt_tokens": input_tokens,
                "completion_tokens": output_tokens,
                "total_tokens": total_tokens,
            },
            prompt_tokens=input_tokens,
            completion_tokens=output_tokens,
            total_tokens=total_tokens,
        )

    async def chat_completion(
        self,
        provider: CloudProviderRecord,
        model: CloudModelRecord,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        max_tokens: int | None = None,
        api_key: str | None = None,
        reasoning_effort: str | None = None,
        on_delta: StreamDeltaCallback | None = None,
    ) -> LLMResponse:
        """Send request to Anthropic /v1/messages and translate back to LLMResponse."""
        url = self._resolve_endpoint(provider)
        headers = self._build_headers(provider, api_key=api_key)
        payload = self.build_payload(
            provider,
            model,
            messages,
            tools=tools,
            max_tokens=max_tokens,
            reasoning_effort=reasoning_effort,
        )

        async with httpx.AsyncClient(
            timeout=build_cloud_streaming_timeout(self.timeout),
            transport=self.transport,
        ) as client:
            if on_delta is not None:
                payload["stream"] = True
                for attempt in (1, 2):
                    try:
                        async with client.stream(
                            "POST", url, headers=headers, json=payload
                        ) as resp:
                            if resp.status_code != 200:
                                raw_err = (await resp.aread()).decode("utf-8", errors="replace")
                                if (
                                    attempt == 1
                                    and "thinking" in payload
                                    and _is_unsupported_reasoning_param_error(
                                        resp.status_code, raw_err
                                    )
                                ):
                                    logger.warning(
                                        "Anthropic model %s (%s) rejected thinking parameter "
                                        "with HTTP %d; retrying once without thinking field.",
                                        provider.name,
                                        model.model_id,
                                        resp.status_code,
                                    )
                                    payload.pop("thinking", None)
                                    continue
                                raise _classify_http_error(
                                    resp.status_code,
                                    raw_err,
                                    resp.headers,
                                    provider=provider,
                                    model=model,
                                    api_key=api_key,
                                )
                            ctype = (resp.headers.get("content-type") or "").lower()
                            if "application/json" in ctype:
                                raw_body = await resp.aread()
                                try:
                                    data = json.loads(raw_body.decode("utf-8", errors="replace"))
                                    blocks = data.get("content")
                                    if not isinstance(blocks, list):
                                        raise ValueError(
                                            "Missing content blocks in Anthropic response"
                                        )
                                except (ValueError, KeyError, TypeError) as exc:
                                    raise CloudAdapterError(
                                        f"Invalid JSON response from {provider.name} "
                                        f"({model.model_id}): {exc}",
                                        provider_id=provider.id,
                                        model_slug=model.id,
                                        status_code=resp.status_code,
                                        retryable=True,
                                    ) from exc
                                parsed = self._parse_nonstream_response(data, blocks, model)
                                if parsed.reasoning_content:
                                    await on_delta("reasoning", parsed.reasoning_content)
                                if parsed.content:
                                    await on_delta("content", parsed.content)
                                return parsed
                            return await self._parse_sse_stream(
                                resp,
                                on_delta=on_delta,
                                default_model=model.model_id,
                            )
                    except httpx.TimeoutException as exc:
                        raise CloudAdapterError(
                            f"{provider.name} ({model.model_id}) timed out: {exc}",
                            provider_id=provider.id,
                            model_slug=model.id,
                            retryable=True,
                        ) from exc
                    except httpx.HTTPError as exc:
                        raise CloudAdapterError(
                            f"{provider.name} ({model.model_id}) network error: {exc}",
                            provider_id=provider.id,
                            model_slug=model.id,
                            retryable=True,
                        ) from exc

            resp_ns: httpx.Response | None = None
            for attempt in (1, 2):
                try:
                    resp_ns = await client.post(url, headers=headers, json=payload)
                except httpx.TimeoutException as exc:
                    raise CloudAdapterError(
                        f"{provider.name} ({model.model_id}) timed out: {exc}",
                        provider_id=provider.id,
                        model_slug=model.id,
                        retryable=True,
                    ) from exc
                except httpx.HTTPError as exc:
                    raise CloudAdapterError(
                        f"{provider.name} ({model.model_id}) network error: {exc}",
                        provider_id=provider.id,
                        model_slug=model.id,
                        retryable=True,
                    ) from exc
                if (
                    attempt == 1
                    and resp_ns.status_code != 200
                    and "thinking" in payload
                    and _is_unsupported_reasoning_param_error(resp_ns.status_code, resp_ns.text)
                ):
                    logger.warning(
                        "Anthropic model %s (%s) rejected thinking parameter with HTTP %d; "
                        "retrying once without thinking field.",
                        provider.name,
                        model.model_id,
                        resp_ns.status_code,
                    )
                    payload.pop("thinking", None)
                    continue
                break

        assert resp_ns is not None
        if resp_ns.status_code != 200:
            raise _classify_http_error(
                resp_ns.status_code,
                resp_ns.text,
                resp_ns.headers,
                provider=provider,
                model=model,
                api_key=api_key,
            )

        try:
            data = resp_ns.json()
            blocks = data.get("content")
            if not isinstance(blocks, list):
                raise ValueError("Missing content blocks in Anthropic response")
        except (ValueError, KeyError, TypeError) as exc:
            raise CloudAdapterError(
                f"Invalid JSON response from {provider.name} ({model.model_id}): {exc}",
                provider_id=provider.id,
                model_slug=model.id,
                status_code=resp_ns.status_code,
                retryable=True,
            ) from exc

        return self._parse_nonstream_response(data, blocks, model)

    async def test_model(
        self,
        provider: CloudProviderRecord,
        model: CloudModelRecord,
        *,
        api_key: str | None = None,
    ) -> CloudProbeResult:
        """Execute a lightweight 2026-10-21 compliant max_tokens=16 probe."""
        t0 = time.perf_counter()
        url = self._resolve_endpoint(provider)
        headers = self._build_headers(provider, api_key=api_key)
        payload = self.build_payload(
            provider,
            model,
            [{"role": "user", "content": "Reply with OK."}],
            max_tokens=16,
        )
        try:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(DEFAULT_PROBE_TIMEOUT_SECONDS),
                transport=self.transport,
            ) as client:
                resp = await client.post(url, headers=headers, json=payload)
        except httpx.TimeoutException as exc:
            elapsed = int((time.perf_counter() - t0) * 1000)
            return CloudProbeResult(
                ok=False,
                status_code=None,
                latency_ms=elapsed,
                error=f"Request timed out: {exc}",
                retryable=True,
            )
        except httpx.HTTPError as exc:
            elapsed = int((time.perf_counter() - t0) * 1000)
            return CloudProbeResult(
                ok=False,
                status_code=None,
                latency_ms=elapsed,
                error=f"Network error: {exc}",
                retryable=True,
            )

        elapsed = int((time.perf_counter() - t0) * 1000)
        if resp.status_code == 200:
            return CloudProbeResult(ok=True, status_code=200, latency_ms=elapsed)

        err = _classify_http_error(
            resp.status_code,
            resp.text,
            resp.headers,
            provider=provider,
            model=model,
            api_key=api_key,
        )
        return CloudProbeResult(
            ok=False,
            status_code=err.status_code,
            latency_ms=elapsed,
            error=err.detail,
            retry_after_seconds=err.retry_after_seconds,
            rate_limited=err.rate_limited,
            hard_error=err.hard_error,
            retryable=err.retryable,
        )
