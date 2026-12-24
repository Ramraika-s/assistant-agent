"""Zero-impact 2-stage context compaction (tool pruning + zero-swap structured handoff)."""

from __future__ import annotations

import inspect
import json
import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal

from assistant_agent.agent.prompt_registry import PromptRegistry
from assistant_agent.agent.prompts import resolve_prompt_target, resolve_worker_system_prompt
from assistant_agent.config import ModelProfile
from assistant_agent.memory.dlp import redact_secrets
from assistant_agent.storage.db import CompactionRecord, Database, MessageRecord, SessionRecord

COMPACTION_SYSTEM_PROMPT = (
    "You are compacting an earlier portion of an ongoing technical conversation into a concise, "
    "lossless handoff summary so the assistant can continue seamlessly without losing facts.\n"
    "Output ONLY clean Markdown using these exact 4 headings:\n"
    "## Goal & Decisions\n"
    "## Exact Files, Commands & Values\n"
    "## Verified Tool Findings\n"
    "## Open Tasks & Next Steps\n\n"
    "Rules:\n"
    "- Preserve exact file paths, service names, numbers, dates, error messages, and decisions.\n"
    "- Merge any previous summary with the new messages; remove redundant chatter.\n"
    "- NEVER include passwords, API keys, bearer tokens, or private keys."
)


@dataclass(frozen=True, slots=True)
class ContextUsage:
    """Live context window usage summary for a conversation session."""

    prompt_tokens: int
    context_window: int
    fill_ratio: float
    auto_compact_threshold: float
    compaction_count: int
    last_compacted_at: str | None = None


@dataclass(frozen=True, slots=True)
class CompactionOutcome:
    """Result of a manual or automatic context compaction attempt."""

    compacted: bool
    reason: str
    compaction: CompactionRecord | None
    context_usage: ContextUsage
    tokens_before: int
    tokens_after: int
    messages_compacted: int
    tool_outputs_pruned: int


def estimate_tokens(text: str) -> int:
    """Deterministic lightweight token estimate (~3.5 chars/token) for fallback sizing."""
    if not text:
        return 0
    return max(1, math.ceil(len(text) / 3.5))


def get_auto_compact_threshold(reasoning_effort: str | None = None) -> float:
    """Return auto-compaction fill threshold (0.75 for thinking on/high, else 0.80)."""
    if reasoning_effort in ("on", "high"):
        return 0.75
    return 0.80


def slice_messages_after_compaction(
    messages: Sequence[MessageRecord],
    latest_compaction: CompactionRecord | None,
) -> list[MessageRecord]:
    """Return messages strictly after latest_compaction.compacted_through_message_id."""
    if latest_compaction is None:
        return list(messages)
    checkpoint_id = latest_compaction.compacted_through_message_id
    for idx, msg in enumerate(messages):
        if msg.id == checkpoint_id:
            return list(messages[idx + 1 :])
    return list(messages)


def estimate_effective_context_tokens(
    messages: Sequence[MessageRecord],
    latest_compaction: CompactionRecord | None,
    *,
    system_prompt_chars: int = 1600,
) -> int:
    """Estimate active prompt tokens from system prompt + latest summary + post-checkpoint msgs."""
    total = estimate_tokens("x" * system_prompt_chars) if system_prompt_chars > 0 else 0
    if latest_compaction is not None:
        total += estimate_tokens(latest_compaction.summary_text) + 24
    for msg in slice_messages_after_compaction(messages, latest_compaction):
        total += estimate_tokens(msg.content) + 8
        if msg.tool_calls_json:
            total += estimate_tokens(msg.tool_calls_json)
    return total


def compute_context_usage(
    session: SessionRecord,
    messages: Sequence[MessageRecord],
    compactions: Sequence[CompactionRecord],
    active_profile: ModelProfile,
    *,
    reasoning_effort: str | None = None,
    system_prompt_chars: int = 1600,
) -> ContextUsage:
    """Compute live context usage combining exact server tokens with deterministic fallback."""
    context_window = max(1024, int(active_profile.context_window))
    threshold = get_auto_compact_threshold(reasoning_effort)
    latest = compactions[-1] if compactions else None
    estimated = estimate_effective_context_tokens(
        messages,
        latest,
        system_prompt_chars=system_prompt_chars,
    )
    prompt_tokens = session.last_prompt_tokens if session.last_prompt_tokens > 0 else estimated
    fill_ratio = round(prompt_tokens / context_window, 4)
    return ContextUsage(
        prompt_tokens=prompt_tokens,
        context_window=context_window,
        fill_ratio=fill_ratio,
        auto_compact_threshold=threshold,
        compaction_count=len(compactions),
        last_compacted_at=latest.created_at if latest is not None else None,
    )


def prune_bulky_tool_outputs(
    history_messages: Sequence[dict[str, Any]],
    *,
    protected_tail_count: int = 4,
    max_tool_chars: int = 600,
) -> tuple[list[dict[str, Any]], int]:
    """Stage A: replace bulky old tool outputs outside the protected recent tail with 1-line stubs.

    Never drops messages or splits assistant tool_calls from their tool responses.
    """
    n = len(history_messages)
    if n == 0:
        return [], 0

    tail_start = max(0, n - max(0, protected_tail_count))
    # Expand tail_start backward if it lands in the middle of a tool-call response block
    while 0 < tail_start < n and history_messages[tail_start].get("role") == "tool":
        tail_start -= 1

    pruned_count = 0
    result: list[dict[str, Any]] = []
    for idx, msg in enumerate(history_messages):
        if idx < tail_start and msg.get("role") == "tool":
            raw_content = msg.get("content")
            if isinstance(raw_content, str) and len(raw_content) > max_tool_chars:
                tool_name = str(msg.get("name") or "tool")
                stub = f"[Compacted tool output ({tool_name}): {len(raw_content)} chars omitted]"
                result.append({**msg, "content": stub})
                pruned_count += 1
                continue
        result.append(dict(msg))
    return result, pruned_count


def _select_compaction_split(
    active_messages: Sequence[MessageRecord],
    keep_recent_turns: int,
) -> tuple[list[MessageRecord], list[MessageRecord]]:
    """Split post-checkpoint messages into (older_to_compact, recent_verbatim) preserving pairs."""
    user_indices = [idx for idx, m in enumerate(active_messages) if m.role == "user"]
    if len(user_indices) <= keep_recent_turns:
        return [], list(active_messages)

    split_idx = user_indices[-keep_recent_turns]
    # Guard against landing inside a tool sequence
    while split_idx > 0 and active_messages[split_idx].role == "tool":
        split_idx -= 1
    if (
        split_idx > 0
        and active_messages[split_idx - 1].role == "assistant"
        and active_messages[split_idx - 1].tool_calls_json
    ):
        split_idx -= 1

    older = list(active_messages[:split_idx])
    recent = list(active_messages[split_idx:])
    return older, recent


def _compaction_thinking_effort(profile: ModelProfile) -> str | None:
    """Force minimal/off thinking on the active model so compaction is fast with zero swap."""
    mode = profile.thinking_mode
    if mode == "none" and profile.supports_reasoning_effort:
        mode = "effort"
    if mode == "toggle":
        return "off"
    if mode == "effort":
        return "low"
    return None


def _format_transcript_for_compaction(
    older_messages: Sequence[MessageRecord],
    *,
    max_tool_chars: int = 600,
) -> tuple[str, int]:
    """Serialize older messages into a clean transcript, applying Stage A tool output pruning."""
    wire_msgs: list[dict[str, Any]] = []
    for msg in older_messages:
        entry: dict[str, Any] = {"role": msg.role, "content": msg.content}
        if msg.role == "tool" and msg.tool_calls_json:
            try:
                meta = json.loads(msg.tool_calls_json)
                if isinstance(meta, dict) and meta.get("name"):
                    entry["name"] = meta["name"]
            except ValueError:
                pass
        wire_msgs.append(entry)

    pruned_msgs, pruned_count = prune_bulky_tool_outputs(
        wire_msgs,
        protected_tail_count=0,
        max_tool_chars=max_tool_chars,
    )
    lines: list[str] = []
    for entry in pruned_msgs:
        role = str(entry.get("role") or "unknown")
        content = str(entry.get("content") or "").strip()
        if not content:
            continue
        if role == "tool":
            tname = entry.get("name") or "tool"
            lines.append(f"tool({tname}): {content}")
        else:
            lines.append(f"{role}: {content[:2500]}")
    return "\n".join(lines), pruned_count


def _select_mid_turn_compaction_split(
    active_messages: Sequence[MessageRecord],
    keep_recent_messages: int = 6,
) -> tuple[list[MessageRecord], list[MessageRecord]]:
    """Split a long single-turn tool loop without splitting tool_calls from tool responses."""
    n = len(active_messages)
    keep = max(2, min(20, int(keep_recent_messages)))
    if n <= keep + 2:
        return [], list(active_messages)

    split_idx = n - keep
    while split_idx > 0 and active_messages[split_idx].role == "tool":
        split_idx -= 1
    if (
        split_idx > 0
        and active_messages[split_idx - 1].role == "assistant"
        and active_messages[split_idx - 1].tool_calls_json
    ):
        split_idx -= 1

    if split_idx < 4:
        return [], list(active_messages)

    return list(active_messages[:split_idx]), list(active_messages[split_idx:])


async def compact_session(
    *,
    db: Database,
    llm_client: Any,
    session: SessionRecord,
    active_profile: ModelProfile,
    profile_name: str,
    trigger: Literal["manual", "auto"] = "manual",
    focus: str | None = None,
    keep_recent_turns: int = 4,
    keep_recent_messages: int = 6,
    allow_mid_turn: bool = False,
    reasoning_effort: str | None = None,
    extra_secrets: Sequence[str] = (),
    system_prompt_chars: int = 1600,
    prompt_registry: PromptRegistry | None = None,
) -> CompactionOutcome:
    """Run lossless 2-stage context compaction on the active model with zero model swap."""
    all_messages = db.get_messages(session.id)
    compactions = db.list_compactions(session.id)
    latest = compactions[-1] if compactions else None
    usage_before = compute_context_usage(
        session,
        all_messages,
        compactions,
        active_profile,
        reasoning_effort=reasoning_effort,
        system_prompt_chars=system_prompt_chars,
    )

    active_messages = slice_messages_after_compaction(all_messages, latest)
    bounded_keep = max(1, min(10, int(keep_recent_turns)))
    older, recent = _select_compaction_split(active_messages, bounded_keep)
    if len(older) < 2 and allow_mid_turn:
        older, recent = _select_mid_turn_compaction_split(
            active_messages, keep_recent_messages=keep_recent_messages
        )

    if len(older) < 2:
        return CompactionOutcome(
            compacted=False,
            reason="Not enough older conversation history to compact yet.",
            compaction=None,
            context_usage=usage_before,
            tokens_before=usage_before.prompt_tokens,
            tokens_after=usage_before.prompt_tokens,
            messages_compacted=0,
            tool_outputs_pruned=0,
        )

    transcript, pruned_count = _format_transcript_for_compaction(older)
    user_parts: list[str] = []
    if latest is not None:
        user_parts.append(f"Previous Compaction Summary:\n{latest.summary_text}")
    if focus and focus.strip():
        user_parts.append(f"User Focus Hint (prioritize preserving details about): {focus.strip()}")
    user_parts.append(f"Older Conversation Messages to Compact:\n{transcript}")

    target = resolve_prompt_target(
        profile_name or active_profile.model,
        model_profile=active_profile,
    )
    compaction_sys_prompt = resolve_worker_system_prompt(
        "compaction",
        registry=prompt_registry,
        db=db,
        target=target,
        fallback_text=COMPACTION_SYSTEM_PROMPT,
    )
    prompt_messages = [
        {"role": "system", "content": compaction_sys_prompt},
        {"role": "user", "content": "\n\n".join(user_parts)},
    ]
    compaction_effort = _compaction_thinking_effort(active_profile)

    sig = inspect.signature(llm_client.chat_completion)
    kwargs: dict[str, Any] = {"tools": None}
    if "max_tokens" in sig.parameters:
        kwargs["max_tokens"] = 1024
    if "reasoning_effort" in sig.parameters:
        kwargs["reasoning_effort"] = compaction_effort
    llm_resp = await llm_client.chat_completion(active_profile, prompt_messages, **kwargs)

    raw_summary = (llm_resp.content or "").strip()
    if not raw_summary:
        raise ValueError("LLM returned an empty compaction summary")
    clean_summary = redact_secrets(raw_summary, extra_secrets)

    checkpoint_msg_id = older[-1].id
    tokens_before = usage_before.prompt_tokens
    estimated_after = (
        estimate_tokens("x" * system_prompt_chars)
        + estimate_tokens(clean_summary)
        + 24
        + sum(
            estimate_tokens(m.content) + 8 + estimate_tokens(m.tool_calls_json or "")
            for m in recent
        )
    )

    record = db.create_compaction(
        session_id=session.id,
        compacted_through_message_id=checkpoint_msg_id,
        summary_text=clean_summary,
        tokens_before=tokens_before,
        tokens_after=estimated_after,
        messages_compacted=len(older),
        tool_outputs_pruned=pruned_count,
        trigger=trigger,
        model_profile=profile_name,
    )
    db.update_session_token_usage(
        session.id,
        estimated_after,
        0,
        active_profile.context_window,
    )

    updated_session = db.get_session(session.id) or session
    updated_compactions = [*compactions, record]
    usage_after = compute_context_usage(
        updated_session,
        all_messages,
        updated_compactions,
        active_profile,
        reasoning_effort=reasoning_effort,
        system_prompt_chars=system_prompt_chars,
    )
    return CompactionOutcome(
        compacted=True,
        reason=(f"Compacted {len(older)} messages ({tokens_before} -> {estimated_after} tokens)."),
        compaction=record,
        context_usage=usage_after,
        tokens_before=tokens_before,
        tokens_after=estimated_after,
        messages_compacted=len(older),
        tool_outputs_pruned=pruned_count,
    )
