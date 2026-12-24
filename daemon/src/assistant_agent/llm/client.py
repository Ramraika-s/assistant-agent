"""Local-only OpenAI-compatible async HTTP client for llama-swap / llama-server."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

import httpx

from assistant_agent.config import ModelProfile, default_model_profiles

logger = logging.getLogger(__name__)

StreamDeltaKind = Literal["reasoning", "content"]
StreamDeltaCallback = Callable[[StreamDeltaKind, str], Awaitable[None]]

VISION_TIMEOUT_SECONDS = 180.0
EMBED_TIMEOUT_SECONDS = 60.0
STREAMING_READ_TIMEOUT_SECONDS = 300.0
STREAMING_CONNECT_TIMEOUT_SECONDS = 30.0
STREAMING_WRITE_TIMEOUT_SECONDS = 60.0
STREAMING_POOL_TIMEOUT_SECONDS = 30.0


def build_streaming_llm_timeout(
    read_timeout: float = STREAMING_READ_TIMEOUT_SECONDS,
) -> httpx.Timeout:
    """Build httpx.Timeout with generous idle read window and no total wall-clock cap."""
    return httpx.Timeout(
        connect=STREAMING_CONNECT_TIMEOUT_SECONDS,
        read=max(STREAMING_READ_TIMEOUT_SECONDS, float(read_timeout)),
        write=STREAMING_WRITE_TIMEOUT_SECONDS,
        pool=STREAMING_POOL_TIMEOUT_SECONDS,
    )


STREAMING_LLM_TIMEOUT = build_streaming_llm_timeout()
_ALLOWED_REASONING_EFFORTS = frozenset({"low", "medium", "high", "xhigh"})
_ALLOWED_TOGGLE_VALUES = frozenset({"off", "on"})
_ALLOWED_THINKING_VALUES = _ALLOWED_REASONING_EFFORTS | _ALLOWED_TOGGLE_VALUES
_EFFORT_DEFAULT_MAX_TOKENS: dict[str, int] = {
    "low": 2048,
    "medium": 4096,
    "high": 8192,
    "xhigh": 12288,
}
_THINK_BLOCK_RE = re.compile(r"<think>(.*?)</think>", re.IGNORECASE | re.DOTALL)
_UNCLOSED_THINK_RE = re.compile(r"<think>(.*)$", re.IGNORECASE | re.DOTALL)
_OPEN_THINK_TAG = "<think>"
_CLOSE_THINK_TAG = "</think>"


def _sanitize_error_preview(raw_text: str, limit: int = 500) -> str:
    """Normalize control characters and bound upstream HTTP error text."""
    cleaned = re.sub(r"[\x00-\x1f\x7f]+", " ", raw_text or "").strip()
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[:limit]


def extract_reasoning_details_text(details: Any) -> str:
    """Extract text from OpenRouter / NVIDIA NIM ``reasoning_details`` arrays."""
    if isinstance(details, str):
        return details
    if not isinstance(details, list):
        return ""
    parts: list[str] = []
    for item in details:
        if isinstance(item, str) and item:
            parts.append(item)
        elif isinstance(item, Mapping):
            for key in ("text", "summary", "content"):
                val = item.get(key)
                if isinstance(val, str) and val:
                    parts.append(val)
                    break
    return "".join(parts)


def extract_reasoning_and_content(message: Mapping[str, Any]) -> tuple[str, str | None]:
    """Extract clean assistant content and reasoning text from an OpenAI-style message."""
    raw_content_val = message.get("content")
    raw_content = raw_content_val if isinstance(raw_content_val, str) else ""

    raw_reasoning = message.get("reasoning_content")
    if not isinstance(raw_reasoning, str) or not raw_reasoning.strip():
        alt_reasoning = message.get("reasoning")
        raw_reasoning = alt_reasoning if isinstance(alt_reasoning, str) else ""
    if not raw_reasoning.strip():
        raw_reasoning = extract_reasoning_details_text(message.get("reasoning_details"))

    think_blocks = [
        match.group(1).strip()
        for match in _THINK_BLOCK_RE.finditer(raw_content)
        if match.group(1).strip()
    ]
    cleaned_content = _THINK_BLOCK_RE.sub("", raw_content) if think_blocks else raw_content

    unclosed_match = _UNCLOSED_THINK_RE.search(cleaned_content)
    if unclosed_match is not None:
        tail = unclosed_match.group(1).strip()
        if tail:
            think_blocks.append(tail)
        cleaned_content = cleaned_content[: unclosed_match.start()]

    if think_blocks or unclosed_match is not None:
        cleaned_content = cleaned_content.strip()

    resolved_reasoning = raw_reasoning.strip()
    if not resolved_reasoning and think_blocks:
        resolved_reasoning = "\n\n".join(think_blocks)

    return cleaned_content, (resolved_reasoning or None)


def _trailing_tag_prefix_len(text: str, tag: str) -> int:
    """Return length of longest trailing suffix of ``text`` matching a prefix of ``tag``."""
    lower = text.lower()
    max_len = min(len(lower), len(tag) - 1)
    for length in range(max_len, 0, -1):
        if lower.endswith(tag[:length]):
            return length
    return 0


class StreamReasoningSplitter:
    """Incrementally separates inline ``<think>...</think>`` (incl. unclosed) from content."""

    def __init__(self) -> None:
        self._in_think = False
        self._buf = ""

    def feed(self, chunk: str) -> list[tuple[StreamDeltaKind, str]]:
        if not chunk:
            return []
        self._buf += chunk
        out: list[tuple[StreamDeltaKind, str]] = []
        while self._buf:
            tag = _CLOSE_THINK_TAG if self._in_think else _OPEN_THINK_TAG
            lower = self._buf.lower()
            idx = lower.find(tag)
            if idx != -1:
                if idx > 0:
                    kind: StreamDeltaKind = "reasoning" if self._in_think else "content"
                    out.append((kind, self._buf[:idx]))
                self._buf = self._buf[idx + len(tag) :]
                self._in_think = not self._in_think
                continue
            hold = _trailing_tag_prefix_len(self._buf, tag)
            emit_len = len(self._buf) - hold
            if emit_len > 0:
                kind = "reasoning" if self._in_think else "content"
                out.append((kind, self._buf[:emit_len]))
                self._buf = self._buf[emit_len:]
            break
        return out

    def flush(self) -> list[tuple[StreamDeltaKind, str]]:
        if not self._buf:
            return []
        kind: StreamDeltaKind = "reasoning" if self._in_think else "content"
        text = self._buf
        self._buf = ""
        return [(kind, text)]


async def parse_openai_sse_stream(
    resp: httpx.Response,
    *,
    on_delta: StreamDeltaCallback | None = None,
    default_model: str | None = None,
) -> LLMResponse:
    """Consume an OpenAI-compatible SSE chat completions stream into an LLMResponse."""
    splitter = StreamReasoningSplitter()
    content_parts: list[str] = []
    reasoning_parts: list[str] = []
    tool_calls_by_index: dict[int, dict[str, str]] = {}
    usage: dict[str, Any] = {}
    model_name: str | None = default_model

    async def _emit_piece(kind: StreamDeltaKind, text: str) -> None:
        if not text:
            return
        if kind == "reasoning":
            reasoning_parts.append(text)
        else:
            content_parts.append(text)
        if on_delta is not None:
            await on_delta(kind, text)

    async for raw_line in resp.aiter_lines():
        line = raw_line.strip()
        if not line or not line.startswith("data:"):
            continue
        data_str = line[5:].strip()
        if not data_str:
            continue
        if data_str == "[DONE]":
            break
        try:
            chunk = json.loads(data_str)
        except ValueError:
            continue
        if not isinstance(chunk, Mapping):
            continue
        if isinstance(chunk.get("model"), str) and chunk["model"]:
            model_name = chunk["model"]
        raw_usage = chunk.get("usage")
        if isinstance(raw_usage, dict) and raw_usage:
            usage = dict(raw_usage)
        choices = chunk.get("choices") or []
        if not isinstance(choices, list) or not choices:
            continue
        delta = (choices[0] or {}).get("delta") if isinstance(choices[0], Mapping) else None
        if not isinstance(delta, Mapping):
            continue

        rc = delta.get("reasoning_content")
        if isinstance(rc, str) and rc:
            await _emit_piece("reasoning", rc)
        else:
            alt_r = delta.get("reasoning")
            if isinstance(alt_r, str) and alt_r:
                await _emit_piece("reasoning", alt_r)
            else:
                details_text = extract_reasoning_details_text(delta.get("reasoning_details"))
                if details_text:
                    await _emit_piece("reasoning", details_text)

        delta_content = delta.get("content")
        if isinstance(delta_content, str) and delta_content:
            for kind, piece in splitter.feed(delta_content):
                await _emit_piece(kind, piece)

        raw_tcs = delta.get("tool_calls")
        if isinstance(raw_tcs, list):
            for list_pos, tc in enumerate(raw_tcs):
                if not isinstance(tc, Mapping):
                    continue
                raw_idx = tc.get("index")
                tc_idx = (
                    raw_idx
                    if isinstance(raw_idx, int) and not isinstance(raw_idx, bool)
                    else list_pos
                )
                slot = tool_calls_by_index.setdefault(
                    tc_idx,
                    {"id": "", "name": "", "arguments": ""},
                )
                tc_id = tc.get("id")
                if isinstance(tc_id, str) and tc_id and not slot["id"]:
                    slot["id"] = tc_id
                fn = tc.get("function")
                if isinstance(fn, Mapping):
                    fn_name = fn.get("name")
                    if isinstance(fn_name, str) and fn_name:
                        slot["name"] += fn_name
                    fn_args = fn.get("arguments")
                    if isinstance(fn_args, str):
                        slot["arguments"] += fn_args
                    elif isinstance(fn_args, Mapping):
                        slot["arguments"] += json.dumps(fn_args)

    for kind, piece in splitter.flush():
        await _emit_piece(kind, piece)

    parsed_calls: list[LLMToolCall] = []
    for idx in sorted(tool_calls_by_index):
        slot = tool_calls_by_index[idx]
        name = slot["name"]
        if not name:
            continue
        call_id = slot["id"] or f"call_{idx}"
        raw_args = slot["arguments"] if slot["arguments"] else "{}"
        parsed_calls.append(LLMToolCall(id=call_id, name=name, arguments_raw=raw_args))

    content = "".join(content_parts)
    reasoning_joined = "".join(reasoning_parts).strip() or None
    prompt_tokens = int(usage.get("prompt_tokens") or 0)
    completion_tokens = int(usage.get("completion_tokens") or 0)
    total_tokens = int(usage.get("total_tokens") or (prompt_tokens + completion_tokens))
    return LLMResponse(
        content=content,
        reasoning_content=reasoning_joined,
        tool_calls=tuple(parsed_calls),
        model=model_name,
        usage=usage,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=total_tokens,
    )


def build_multimodal_user_content(
    text: str,
    image_data_uris: Sequence[str],
) -> list[dict[str, Any]]:
    """Build OpenAI-compatible multimodal user message content parts."""
    parts: list[dict[str, Any]] = [{"type": "text", "text": text}]
    for uri in image_data_uris:
        parts.append({"type": "image_url", "image_url": {"url": uri}})
    return parts


class LocalLLMUnavailableError(RuntimeError):
    """Raised when local inference on 127.0.0.1 is unreachable, times out, or errors."""


class LocalToolCallJsonParseError(LocalLLMUnavailableError):
    """Raised when local llama-server HTTP 500 fails to parse tool call arguments as JSON."""

    def __init__(
        self,
        message: str,
        *,
        raw_error: str = "",
        status_code: int = 500,
    ) -> None:
        super().__init__(message)
        self.raw_error = raw_error
        self.status_code = status_code


def is_tool_call_json_parse_error(body: str) -> bool:
    """Return True if an upstream HTTP 500 body indicates tool-call JSON parse failure."""
    lower = (body or "").lower()
    return (
        "failed to parse tool call arguments as json" in lower
        or "json.exception.parse_error" in lower
    )


def sanitize_tool_arguments_json(raw_args: Any) -> str:
    """Guarantee an OpenAI tool_call function.arguments value is a valid JSON object string."""
    if isinstance(raw_args, Mapping):
        return json.dumps(dict(raw_args), separators=(",", ":"))
    if not isinstance(raw_args, str) or not raw_args.strip():
        return "{}"
    try:
        parsed = json.loads(raw_args)
    except ValueError as exc:
        return json.dumps(
            {
                "_malformed_json": True,
                "parse_error": str(exc)[:240],
                "raw_preview": raw_args[:240],
            }
        )
    if isinstance(parsed, dict):
        return raw_args
    return json.dumps(
        {
            "_malformed_json": True,
            "parse_error": f"Expected JSON object, got {type(parsed).__name__}",
            "raw_preview": raw_args[:240],
        }
    )


def sanitize_messages_tool_calls(
    messages: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Return a copy of messages with every assistant.tool_calls[].function.arguments valid JSON."""
    sanitized: list[dict[str, Any]] = []
    for msg in messages:
        copied = dict(msg)
        if copied.get("role") == "assistant" and isinstance(copied.get("tool_calls"), list):
            clean_tcs: list[Any] = []
            for tc in copied["tool_calls"]:
                if not isinstance(tc, Mapping):
                    clean_tcs.append(tc)
                    continue
                tc_copy = dict(tc)
                fn = tc_copy.get("function")
                if isinstance(fn, Mapping):
                    fn_copy = dict(fn)
                    fn_copy["arguments"] = sanitize_tool_arguments_json(fn_copy.get("arguments"))
                    tc_copy["function"] = fn_copy
                clean_tcs.append(tc_copy)
            copied["tool_calls"] = clean_tcs
        sanitized.append(copied)
    return sanitized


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
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0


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
            timeout=build_streaming_llm_timeout(timeout),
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
        max_tokens: int | None = None,
        reasoning_effort: str | None = None,
    ) -> dict[str, Any]:
        """Build the OpenAI-compatible payload with unified per-model thinking & sampling."""
        if reasoning_effort is not None and reasoning_effort not in _ALLOWED_THINKING_VALUES:
            raise ValueError(
                f"Invalid reasoning_effort {reasoning_effort!r}; "
                f"expected one of {sorted(_ALLOWED_THINKING_VALUES)}"
            )

        mode = profile.thinking_mode
        if mode == "none" and profile.supports_reasoning_effort:
            mode = "effort"

        temperature = profile.temperature
        top_p = profile.top_p
        top_k = profile.top_k
        min_p = profile.min_p
        repeat_penalty = profile.repeat_penalty
        presence_penalty = profile.presence_penalty
        effective_max_tokens = max_tokens if max_tokens is not None else 2048
        template_kwargs: dict[str, Any] = {}
        payload_reasoning_effort: str | None = None

        if mode == "effort":
            valid_efforts = set(
                profile.thinking_options
                or list(profile.reasoning_efforts)
                or _ALLOWED_REASONING_EFFORTS
            )
            if reasoning_effort in valid_efforts:
                resolved_effort = reasoning_effort
            elif reasoning_effort == "xhigh" and "high" in valid_efforts:
                resolved_effort = "high"
            else:
                resolved_effort = (
                    profile.default_thinking
                    or profile.default_reasoning_effort
                    or profile.reasoning_effort
                )
            if resolved_effort is not None:
                payload_reasoning_effort = resolved_effort
                template_kwargs["reasoning_effort"] = resolved_effort
                if max_tokens is None:
                    effective_max_tokens = _EFFORT_DEFAULT_MAX_TOKENS.get(resolved_effort, 4096)
        elif mode == "toggle":
            valid_toggles = set(profile.thinking_options or _ALLOWED_TOGGLE_VALUES)
            if reasoning_effort in valid_toggles:
                resolved_toggle = reasoning_effort
            else:
                resolved_toggle = profile.default_thinking or (
                    "on" if profile.enable_thinking else "off"
                )
            if resolved_toggle == "on":
                template_kwargs["enable_thinking"] = True
                temperature = 0.6
                top_p = 0.95
                top_k = 20
                min_p = 0.0
                presence_penalty = 0.0
                repeat_penalty = 1.0
                if max_tokens is None:
                    effective_max_tokens = 8192
            else:
                template_kwargs["enable_thinking"] = False
                temperature = 0.7
                top_p = 0.8
                top_k = 20
                min_p = 0.0
                presence_penalty = 1.5
                repeat_penalty = 1.0
                if max_tokens is None:
                    effective_max_tokens = 2048
        else:
            if profile.enable_thinking is not None:
                template_kwargs["enable_thinking"] = profile.enable_thinking
            if profile.reasoning_effort is not None:
                payload_reasoning_effort = profile.reasoning_effort

        if tools and max_tokens is None and effective_max_tokens < 4096:
            effective_max_tokens = min(4096, max(2048, profile.context_window // 4))

        sanitized_messages = sanitize_messages_tool_calls(messages)
        payload: dict[str, Any] = {
            "model": profile.model,
            "messages": sanitized_messages,
            "temperature": temperature,
            "top_p": top_p,
            "top_k": top_k,
            "min_p": min_p,
            "repeat_penalty": repeat_penalty,
            "presence_penalty": presence_penalty,
            "max_tokens": effective_max_tokens,
        }
        if tools:
            payload["tools"] = tools
            if not profile.supports_parallel_tool_calls:
                payload["parallel_tool_calls"] = False
        if payload_reasoning_effort is not None:
            payload["reasoning_effort"] = payload_reasoning_effort
        if template_kwargs:
            payload["chat_template_kwargs"] = template_kwargs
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
        max_tokens: int | None = None,
        reasoning_effort: str | None = None,
        on_delta: StreamDeltaCallback | None = None,
    ) -> LLMResponse:
        """Execute a chat completion against local inference with zero cloud fallback."""
        payload = self.build_payload(
            profile,
            messages,
            tools=tools,
            max_tokens=max_tokens,
            reasoning_effort=reasoning_effort,
        )
        req_timeout = (
            httpx.Timeout(
                connect=STREAMING_CONNECT_TIMEOUT_SECONDS,
                read=max(VISION_TIMEOUT_SECONDS, float(self.timeout)),
                write=STREAMING_WRITE_TIMEOUT_SECONDS,
                pool=STREAMING_POOL_TIMEOUT_SECONDS,
            )
            if profile.supports_vision
            else build_streaming_llm_timeout(self.timeout)
        )
        if on_delta is not None:
            payload["stream"] = True
            for attempt in (1, 2):
                try:
                    async with self._client.stream(
                        "POST",
                        "/chat/completions",
                        json=payload,
                        timeout=req_timeout,
                    ) as resp:
                        if resp.status_code != 200:
                            raw_err = (await resp.aread()).decode("utf-8", errors="replace")
                            body_preview = _sanitize_error_preview(raw_err, limit=500)
                            if resp.status_code >= 500:
                                logger.warning(
                                    "Local LLM returned HTTP %d from %s/chat/completions "
                                    "(attempt %d/2): %s",
                                    resp.status_code,
                                    self.base_url,
                                    attempt,
                                    body_preview,
                                )
                                if resp.status_code == 500 and is_tool_call_json_parse_error(
                                    raw_err
                                ):
                                    raise LocalToolCallJsonParseError(
                                        "Local LLM failed to parse tool call arguments as JSON: "
                                        f"{body_preview[:400]}",
                                        raw_error=body_preview,
                                        status_code=500,
                                    )
                                if resp.status_code == 500 and attempt == 1:
                                    continue
                            raise LocalLLMUnavailableError(
                                f"Local LLM returned HTTP {resp.status_code} from "
                                f"{self.base_url}/chat/completions: {body_preview[:400]}"
                            )
                        ctype = (resp.headers.get("content-type") or "").lower()
                        if "application/json" in ctype:
                            raw_body = await resp.aread()
                            try:
                                data = json.loads(raw_body.decode("utf-8", errors="replace"))
                                choices = data.get("choices") or []
                                if not choices:
                                    raise ValueError("Missing choices in LLM response")
                                msg = choices[0].get("message") or {}
                            except (ValueError, KeyError, IndexError, TypeError) as exc:
                                raise LocalLLMUnavailableError(
                                    f"Invalid JSON response from local LLM: {exc}"
                                ) from exc
                            parsed = self._parse_nonstream_response(data, msg)
                            if parsed.reasoning_content:
                                await on_delta("reasoning", parsed.reasoning_content)
                            if parsed.content:
                                await on_delta("content", parsed.content)
                            return parsed
                        return await parse_openai_sse_stream(
                            resp,
                            on_delta=on_delta,
                            default_model=profile.model,
                        )
                except httpx.TimeoutException as exc:
                    raise LocalLLMUnavailableError(
                        f"Local LLM request timed out at {self.base_url}/chat/completions: {exc}"
                    ) from exc
                except httpx.HTTPError as exc:
                    raise LocalLLMUnavailableError(
                        f"Local LLM unreachable at {self.base_url}/chat/completions: {exc}"
                    ) from exc

        resp_nonstream: httpx.Response | None = None
        for attempt in (1, 2):
            try:
                resp_nonstream = await self._client.post(
                    "/chat/completions", json=payload, timeout=req_timeout
                )
            except httpx.TimeoutException as exc:
                raise LocalLLMUnavailableError(
                    f"Local LLM request timed out at {self.base_url}/chat/completions: {exc}"
                ) from exc
            except httpx.HTTPError as exc:
                raise LocalLLMUnavailableError(
                    f"Local LLM unreachable at {self.base_url}/chat/completions: {exc}"
                ) from exc

            if resp_nonstream.status_code == 200:
                break

            body_preview = _sanitize_error_preview(resp_nonstream.text, limit=500)
            if resp_nonstream.status_code >= 500:
                logger.warning(
                    "Local LLM returned HTTP %d from %s/chat/completions (attempt %d/2): %s",
                    resp_nonstream.status_code,
                    self.base_url,
                    attempt,
                    body_preview,
                )
                if resp_nonstream.status_code == 500 and is_tool_call_json_parse_error(
                    resp_nonstream.text
                ):
                    raise LocalToolCallJsonParseError(
                        "Local LLM failed to parse tool call arguments as JSON: "
                        f"{body_preview[:400]}",
                        raw_error=body_preview,
                        status_code=500,
                    )
                if resp_nonstream.status_code == 500 and attempt == 1:
                    continue

            raise LocalLLMUnavailableError(
                f"Local LLM returned HTTP {resp_nonstream.status_code} from "
                f"{self.base_url}/chat/completions: {body_preview[:400]}"
            )

        assert resp_nonstream is not None

        try:
            data = resp_nonstream.json()
            choices = data.get("choices") or []
            if not choices:
                raise ValueError("Missing choices in LLM response")
            msg = choices[0].get("message") or {}
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise LocalLLMUnavailableError(f"Invalid JSON response from local LLM: {exc}") from exc

        return self._parse_nonstream_response(data, msg)

    @staticmethod
    def _parse_nonstream_response(data: Mapping[str, Any], msg: Mapping[str, Any]) -> LLMResponse:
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
            model=data.get("model"),
            usage=usage,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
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
            reasoning_effort="off",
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

    async def embed_texts(
        self,
        texts: list[str],
        model: str = "embed",
    ) -> list[list[float]]:
        """Generate dense embeddings via local llama-swap /v1/embeddings (zero cloud fallback)."""
        if not texts:
            return []

        payload = {"model": model, "input": texts}
        try:
            resp = await self._client.post(
                "/embeddings",
                json=payload,
                timeout=httpx.Timeout(EMBED_TIMEOUT_SECONDS),
            )
        except httpx.TimeoutException as exc:
            raise LocalLLMUnavailableError(
                f"Local embeddings request timed out at {self.base_url}/embeddings: {exc}"
            ) from exc
        except httpx.HTTPError as exc:
            raise LocalLLMUnavailableError(
                f"Local embeddings endpoint unreachable at {self.base_url}/embeddings: {exc}"
            ) from exc

        if resp.status_code != 200:
            body_preview = resp.text[:400]
            raise LocalLLMUnavailableError(
                f"Local embeddings returned HTTP {resp.status_code} from "
                f"{self.base_url}/embeddings: {body_preview}"
            )

        try:
            data = resp.json()
            items = data.get("data")
            if not isinstance(items, list) or len(items) != len(texts):
                raise ValueError(
                    f"Expected {len(texts)} embedding items, got "
                    f"{len(items) if isinstance(items, list) else type(items).__name__}"
                )
            indexed: list[tuple[int, list[float]]] = []
            for idx, item in enumerate(items):
                if not isinstance(item, dict):
                    raise ValueError("Embedding item must be an object")
                raw_vec = item.get("embedding")
                if not isinstance(raw_vec, list) or not raw_vec:
                    raise ValueError("Embedding vector must be a non-empty list")
                vec: list[float] = []
                for val in raw_vec:
                    if isinstance(val, bool) or not isinstance(val, (int, float)):
                        raise ValueError("Embedding vector elements must be numeric")
                    vec.append(float(val))
                order = item.get("index", idx)
                if isinstance(order, bool) or not isinstance(order, int):
                    order = idx
                indexed.append((order, vec))
            indexed.sort(key=lambda pair: pair[0])
            return [vec for _, vec in indexed]
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise LocalLLMUnavailableError(
                f"Invalid JSON response from local embeddings endpoint: {exc}"
            ) from exc
