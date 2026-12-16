"""Policy-gated bounded ReAct orchestrator for assistant-agent."""

from __future__ import annotations

import inspect
import json
import time
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass
from typing import Any, Literal

from assistant_agent.config import DaemonConfig, ModelProfile
from assistant_agent.llm import LLMResponse, LLMToolCall, LocalLLMClient
from assistant_agent.mcp import MCPHub, canonical_to_wire_name, wire_to_canonical_name
from assistant_agent.policy import PolicyDecision, PolicyEngine
from assistant_agent.storage import ApprovalRecord, ApprovalStatus, Database, MessageRecord
from assistant_agent.vision import DEFAULT_VISION_PROMPT, VisionInspector

from .prompts import DEFAULT_PROMPT_SECTIONS, compose_system_prompt

SYSTEM_PROMPT = compose_system_prompt(DEFAULT_PROMPT_SECTIONS)

VISION_INSPECT_TOOL_SCHEMA: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "vision__inspect_image",
        "description": (
            "Inspect a local PNG, JPEG, or WEBP image (such as a captured screenshot) "
            "using the local multimodal vision model."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Path to the local image file (.png, .jpg, .jpeg, .webp).",
                },
                "prompt": {
                    "type": "string",
                    "description": "Optional question or instruction for analyzing the image.",
                },
            },
            "required": ["path"],
        },
    },
}

EventCallback = Callable[[str, dict[str, Any]], Awaitable[None] | None]


@dataclass(frozen=True, slots=True)
class ToolEvent:
    """Structured summary of a single policy-gated tool evaluation/execution."""

    audit_id: str
    tool_name: str
    policy_tier: str
    decision: str
    approval_status: str | None
    result_summary: str | None = None
    error_text: str | None = None
    duration_ms: int | None = None


@dataclass(frozen=True, slots=True)
class TurnResult:
    """Outcome of a single user turn in a conversation session."""

    session_id: str
    status: Literal["completed", "awaiting_approval"]
    assistant_message: MessageRecord | None
    tool_events: tuple[ToolEvent, ...]
    pending_approvals: tuple[ApprovalRecord, ...]
    tool_trace: tuple[dict[str, Any], ...] = ()


@dataclass(frozen=True, slots=True)
class ApprovalResolutionResult:
    """Outcome of approving or denying a pending tool approval."""

    approval: ApprovalRecord
    assistant_message: MessageRecord | None
    result_summary: str | None = None
    error_text: str | None = None
    duration_ms: int | None = None


def _truncate_summary(text: str, limit: int = 1000) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + "... [truncated]"


def _parse_tool_arguments(raw: str) -> tuple[dict[str, Any] | None, str | None]:
    try:
        parsed = json.loads(raw) if raw.strip() else {}
    except json.JSONDecodeError as exc:
        return None, f"Invalid JSON tool arguments: {exc}"
    if not isinstance(parsed, dict):
        return None, "Tool arguments JSON must decode to an object"
    return parsed, None


def _serialize_openai_tool_calls(tool_calls: tuple[LLMToolCall, ...]) -> list[dict[str, Any]]:
    return [
        {
            "id": tc.id,
            "type": "function",
            "function": {"name": tc.name, "arguments": tc.arguments_raw},
        }
        for tc in tool_calls
    ]


async def _emit(
    callback: EventCallback | None,
    event_type: str,
    payload: dict[str, Any],
) -> None:
    if callback is None:
        return
    maybe_coro = callback(event_type, payload)
    if inspect.isawaitable(maybe_coro):
        await maybe_coro


class AgentOrchestrator:
    """Bounded ReAct orchestrator enforcing deterministic policy and approvals."""

    def __init__(
        self,
        *,
        config: DaemonConfig,
        db: Database,
        policy: PolicyEngine,
        llm_client: LocalLLMClient,
        mcp_hub: MCPHub,
        vision_inspector: VisionInspector | None = None,
        max_steps: int = 8,
    ) -> None:
        self.config = config
        self.db = db
        self.policy = policy
        self.llm_client = llm_client
        self.mcp_hub = mcp_hub
        self.vision_inspector = (
            vision_inspector
            if vision_inspector is not None
            else VisionInspector(
                llm_client=llm_client,
                config=config,
                repo_root=policy._repo_root,
                home_dir=policy._home_dir,
            )
        )
        self.max_steps = max_steps

    def _get_session(self, session_id: str) -> Any:
        sessions = {s.id: s for s in self.db.list_sessions(limit=1000)}
        if session_id not in sessions:
            raise KeyError(f"Session not found: {session_id!r}")
        return sessions[session_id]

    def _compose_system_prompt(self) -> str:
        sections = self.db.get_prompt_sections()
        user_profile = self.db.get_user_profile()
        display_name = str(user_profile.get("display_name") or "")
        return compose_system_prompt(sections, user_display_name=display_name)

    def _build_openai_messages(self, session_id: str) -> list[dict[str, Any]]:
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": self._compose_system_prompt()}
        ]
        for msg in self.db.get_messages(session_id):
            if msg.role == "assistant":
                entry: dict[str, Any] = {"role": "assistant", "content": msg.content}
                if msg.tool_calls_json:
                    entry["tool_calls"] = json.loads(msg.tool_calls_json)
                messages.append(entry)
            elif msg.role == "tool":
                meta = json.loads(msg.tool_calls_json) if msg.tool_calls_json else {}
                entry = {
                    "role": "tool",
                    "content": msg.content,
                }
                if isinstance(meta, dict) and meta.get("tool_call_id"):
                    entry["tool_call_id"] = meta["tool_call_id"]
                if isinstance(meta, dict) and meta.get("name"):
                    entry["name"] = meta["name"]
                messages.append(entry)
            else:
                messages.append({"role": msg.role, "content": msg.content})
        return messages

    def _append_tool_message(
        self,
        session_id: str,
        *,
        tool_call_id: str,
        wire_name: str,
        content: str,
    ) -> MessageRecord:
        return self.db.add_message(
            session_id,
            "tool",
            content,
            tool_calls_json=json.dumps(
                {"tool_call_id": tool_call_id, "name": wire_name},
                sort_keys=True,
                separators=(",", ":"),
            ),
        )

    def _list_policy_filtered_tools(self) -> list[dict[str, Any]]:
        allowed_names = self.policy.registered_tool_names()
        sig = inspect.signature(self.mcp_hub.list_openai_tools)
        if "allowed_canonical_names" in sig.parameters:
            filtered = list(self.mcp_hub.list_openai_tools(allowed_canonical_names=allowed_names))
        else:
            raw_tools = self.mcp_hub.list_openai_tools()
            filtered = []
            for item in raw_tools:
                wire_name = (item.get("function") or {}).get("name")
                if not isinstance(wire_name, str):
                    continue
                try:
                    canonical = wire_to_canonical_name(wire_name)
                except ValueError:
                    continue
                if canonical in allowed_names:
                    filtered.append(item)
        if "vision.inspect_image" in allowed_names:
            existing_names = {(item.get("function") or {}).get("name") for item in filtered}
            if "vision__inspect_image" not in existing_names:
                filtered.append(VISION_INSPECT_TOOL_SCHEMA)
        return filtered

    async def _execute_tool(self, canonical_name: str, arguments: dict[str, Any]) -> str:
        if canonical_name == "vision.inspect_image":
            raw_prompt = arguments.get("prompt")
            prompt = (
                raw_prompt
                if isinstance(raw_prompt, str) and raw_prompt.strip()
                else DEFAULT_VISION_PROMPT
            )
            result = await self.vision_inspector.inspect_image(
                path=str(arguments.get("path", "")),
                prompt=prompt,
                dry_run=bool(arguments.get("dry_run", False)),
            )
            return json.dumps(result)
        return await self.mcp_hub.call_tool(canonical_name, arguments)

    async def _call_chat_completion(
        self,
        profile: ModelProfile,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None,
        reasoning_effort: Literal["low", "medium", "high"] | None,
    ) -> LLMResponse:
        sig = inspect.signature(self.llm_client.chat_completion)
        if "reasoning_effort" in sig.parameters:
            return await self.llm_client.chat_completion(
                profile,
                messages,
                tools=tools,
                reasoning_effort=reasoning_effort,
            )
        return await self.llm_client.chat_completion(
            profile,
            messages,
            tools=tools,
        )

    async def run_turn(
        self,
        session_id: str,
        user_content: str,
        *,
        model_profile: str | None = None,
        reasoning_effort: Literal["low", "medium", "high"] | None = None,
        on_event: EventCallback | None = None,
    ) -> TurnResult:
        """Run a policy-gated bounded ReAct turn for a user message."""
        session = self._get_session(session_id)
        profile_name = model_profile or session.model_profile
        user_profile = self.db.get_user_profile()
        user_default_effort = user_profile.get("default_reasoning_effort")
        profile, resolved_effort = self.config.resolve_profile_and_effort(
            profile_name,
            reasoning_effort,
            user_default_reasoning_effort=user_default_effort,
        )

        self.db.add_message(session_id, "user", user_content)
        await _emit(
            on_event,
            "turn_started",
            {
                "session_id": session_id,
                "model_profile": profile_name,
                "reasoning_effort": resolved_effort,
            },
        )

        tools_schema = self._list_policy_filtered_tools()
        tool_events: list[ToolEvent] = []
        tool_trace: list[dict[str, Any]] = []
        pending_approvals: list[ApprovalRecord] = []
        accumulated_reasoning: list[str] = []

        for _step in range(self.max_steps):
            messages = self._build_openai_messages(session_id)
            response: LLMResponse = await self._call_chat_completion(
                profile,
                messages,
                tools=tools_schema or None,
                reasoning_effort=resolved_effort,
            )

            if response.reasoning_content and response.reasoning_content.strip():
                chunk_text = response.reasoning_content.strip()
                accumulated_reasoning.append(chunk_text)
                await _emit(
                    on_event,
                    "reasoning_chunk",
                    {"session_id": session_id, "step": _step, "text": chunk_text},
                )
                await _emit(
                    on_event,
                    "reasoning_done",
                    {
                        "session_id": session_id,
                        "step": _step,
                        "reasoning_content": "\n\n".join(accumulated_reasoning),
                    },
                )

            if not response.tool_calls:
                combined_reasoning = "\n\n".join(accumulated_reasoning) or None
                assistant_msg = self.db.add_message(
                    session_id,
                    "assistant",
                    response.content,
                    reasoning_content=combined_reasoning,
                    tool_trace=tool_trace or None,
                )
                await _emit(
                    on_event,
                    "assistant_message",
                    {
                        "session_id": session_id,
                        "message_id": assistant_msg.id,
                        "content": assistant_msg.content,
                        "reasoning_content": assistant_msg.reasoning_content,
                        "tool_trace": tool_trace,
                    },
                )
                return TurnResult(
                    session_id=session_id,
                    status="completed",
                    assistant_message=assistant_msg,
                    tool_events=tuple(tool_events),
                    pending_approvals=tuple(pending_approvals),
                    tool_trace=tuple(tool_trace),
                )

            self.db.add_message(
                session_id,
                "assistant",
                response.content,
                reasoning_content=response.reasoning_content,
                tool_calls=_serialize_openai_tool_calls(response.tool_calls),
            )

            for tc in response.tool_calls:
                try:
                    canonical_name = wire_to_canonical_name(tc.name)
                except ValueError:
                    canonical_name = tc.name

                args, parse_error = _parse_tool_arguments(tc.arguments_raw)
                trace_args: Any = args if args is not None else {"raw": tc.arguments_raw}
                await _emit(
                    on_event,
                    "tool_call_started",
                    {
                        "session_id": session_id,
                        "call_id": tc.id,
                        "tool_name": canonical_name,
                        "arguments": trace_args,
                    },
                )

                if parse_error is not None or args is None:
                    audit = self.db.record_audit_event(
                        session_id=session_id,
                        tool_name=canonical_name,
                        arguments={"raw": tc.arguments_raw},
                        policy_tier="unknown",
                        decision=PolicyDecision.DENY.value,
                        approval_status="denied",
                        error_text=parse_error,
                    )
                    self._append_tool_message(
                        session_id,
                        tool_call_id=tc.id,
                        wire_name=tc.name,
                        content=json.dumps({"ok": False, "error": parse_error}),
                    )
                    event = ToolEvent(
                        audit_id=audit.id,
                        tool_name=canonical_name,
                        policy_tier="unknown",
                        decision=PolicyDecision.DENY.value,
                        approval_status="denied",
                        error_text=parse_error,
                    )
                    tool_events.append(event)
                    trace_entry = {
                        "call_id": tc.id,
                        "tool_name": canonical_name,
                        "arguments": trace_args,
                        "output": parse_error,
                        "tier": "unknown",
                        "decision": PolicyDecision.DENY.value,
                        "duration_ms": None,
                        "status": "denied",
                    }
                    tool_trace.append(trace_entry)
                    await _emit(
                        on_event,
                        "tool_call_finished",
                        {"session_id": session_id, **trace_entry},
                    )
                    await _emit(on_event, "tool_event", asdict(event))
                    continue

                evaluation = self.policy.evaluate(canonical_name, args)
                tier_label = (
                    evaluation.tier.value if evaluation.tier is not None else "unregistered"
                )

                if evaluation.decision is PolicyDecision.DENY:
                    audit = self.db.record_audit_event(
                        session_id=session_id,
                        tool_name=canonical_name,
                        arguments=args,
                        policy_tier=tier_label,
                        decision=evaluation.decision.value,
                        approval_status="denied",
                        error_text=evaluation.reason,
                    )
                    self._append_tool_message(
                        session_id,
                        tool_call_id=tc.id,
                        wire_name=tc.name,
                        content=json.dumps(
                            {
                                "ok": False,
                                "policy_denied": True,
                                "reason": evaluation.reason,
                            }
                        ),
                    )
                    event = ToolEvent(
                        audit_id=audit.id,
                        tool_name=canonical_name,
                        policy_tier=tier_label,
                        decision=evaluation.decision.value,
                        approval_status="denied",
                        error_text=evaluation.reason,
                    )
                    tool_events.append(event)
                    trace_entry = {
                        "call_id": tc.id,
                        "tool_name": canonical_name,
                        "arguments": args,
                        "output": evaluation.reason,
                        "tier": tier_label,
                        "decision": evaluation.decision.value,
                        "duration_ms": None,
                        "status": "denied",
                    }
                    tool_trace.append(trace_entry)
                    await _emit(
                        on_event,
                        "tool_call_finished",
                        {"session_id": session_id, **trace_entry},
                    )
                    await _emit(on_event, "tool_event", asdict(event))
                    continue

                if evaluation.decision is PolicyDecision.AUTO_ALLOW:
                    audit = self.db.record_audit_event(
                        session_id=session_id,
                        tool_name=canonical_name,
                        arguments=args,
                        policy_tier=tier_label,
                        decision=evaluation.decision.value,
                        approval_status="auto_allowed",
                    )
                    t0 = time.monotonic()
                    try:
                        tool_output = await self._execute_tool(canonical_name, args)
                        elapsed_ms = int((time.monotonic() - t0) * 1000)
                        summary = _truncate_summary(tool_output)
                        self.db.update_audit_result(
                            audit.id,
                            result_summary=summary,
                            duration_ms=elapsed_ms,
                        )
                        self._append_tool_message(
                            session_id,
                            tool_call_id=tc.id,
                            wire_name=tc.name,
                            content=tool_output,
                        )
                        event = ToolEvent(
                            audit_id=audit.id,
                            tool_name=canonical_name,
                            policy_tier=tier_label,
                            decision=evaluation.decision.value,
                            approval_status="auto_allowed",
                            result_summary=summary,
                            duration_ms=elapsed_ms,
                        )
                        trace_entry = {
                            "call_id": tc.id,
                            "tool_name": canonical_name,
                            "arguments": args,
                            "output": summary,
                            "tier": tier_label,
                            "decision": evaluation.decision.value,
                            "duration_ms": elapsed_ms,
                            "status": "completed",
                        }
                    except Exception as exc:
                        elapsed_ms = int((time.monotonic() - t0) * 1000)
                        err_text = str(exc)
                        self.db.update_audit_result(
                            audit.id,
                            error_text=err_text,
                            duration_ms=elapsed_ms,
                        )
                        self._append_tool_message(
                            session_id,
                            tool_call_id=tc.id,
                            wire_name=tc.name,
                            content=json.dumps({"ok": False, "error": err_text}),
                        )
                        event = ToolEvent(
                            audit_id=audit.id,
                            tool_name=canonical_name,
                            policy_tier=tier_label,
                            decision=evaluation.decision.value,
                            approval_status="auto_allowed",
                            error_text=err_text,
                            duration_ms=elapsed_ms,
                        )
                        trace_entry = {
                            "call_id": tc.id,
                            "tool_name": canonical_name,
                            "arguments": args,
                            "output": _truncate_summary(err_text),
                            "tier": tier_label,
                            "decision": evaluation.decision.value,
                            "duration_ms": elapsed_ms,
                            "status": "error",
                        }
                    tool_events.append(event)
                    tool_trace.append(trace_entry)
                    await _emit(
                        on_event,
                        "tool_call_finished",
                        {"session_id": session_id, **trace_entry},
                    )
                    await _emit(on_event, "tool_event", asdict(event))
                    continue

                # Tier 1 / Tier 2: obtain deterministic preview
                if evaluation.tool_supports_dry_run:
                    dry_run_args = {**args, "dry_run": True}
                    try:
                        dry_run_preview = await self._execute_tool(canonical_name, dry_run_args)
                    except Exception as exc:
                        dry_run_preview = json.dumps({"ok": False, "preview_error": str(exc)})
                else:
                    dry_run_preview = json.dumps(
                        {
                            "ok": True,
                            "dry_run": True,
                            "external_preview": True,
                            "tool_name": canonical_name,
                            "arguments": args,
                            "reason": evaluation.reason,
                            "message": (
                                "External tool does not support dry-run; "
                                "it will execute with these exact arguments only after approval."
                            ),
                        },
                        indent=2,
                    )

                audit = self.db.record_audit_event(
                    session_id=session_id,
                    tool_name=canonical_name,
                    arguments=args,
                    policy_tier=tier_label,
                    decision=evaluation.decision.value,
                    dry_run_preview=dry_run_preview,
                    approval_status=ApprovalStatus.PENDING.value,
                )
                approval = self.db.create_approval(
                    audit_id=audit.id,
                    session_id=session_id,
                    tool_name=canonical_name,
                    arguments=args,
                    policy_tier=tier_label,
                    dry_run_preview=dry_run_preview,
                )
                self._append_tool_message(
                    session_id,
                    tool_call_id=tc.id,
                    wire_name=tc.name,
                    content=json.dumps(
                        {
                            "ok": True,
                            "status": "awaiting_approval",
                            "approval_id": approval.id,
                            "dry_run_preview": dry_run_preview,
                        }
                    ),
                )
                pending_approvals.append(approval)
                preview_summary = _truncate_summary(dry_run_preview)
                event = ToolEvent(
                    audit_id=audit.id,
                    tool_name=canonical_name,
                    policy_tier=tier_label,
                    decision=evaluation.decision.value,
                    approval_status=ApprovalStatus.PENDING.value,
                    result_summary=preview_summary,
                )
                tool_events.append(event)
                trace_entry = {
                    "call_id": tc.id,
                    "tool_name": canonical_name,
                    "arguments": args,
                    "output": preview_summary,
                    "tier": tier_label,
                    "decision": evaluation.decision.value,
                    "duration_ms": None,
                    "status": "awaiting_approval",
                }
                tool_trace.append(trace_entry)
                await _emit(
                    on_event,
                    "tool_call_finished",
                    {"session_id": session_id, **trace_entry},
                )
                await _emit(on_event, "tool_event", asdict(event))
                await _emit(
                    on_event,
                    "approval_required",
                    {
                        "approval_id": approval.id,
                        "audit_id": approval.audit_id,
                        "session_id": session_id,
                        "tool_name": approval.tool_name,
                        "policy_tier": approval.policy_tier,
                        "dry_run_preview": approval.dry_run_preview,
                    },
                )

            if pending_approvals:
                return TurnResult(
                    session_id=session_id,
                    status="awaiting_approval",
                    assistant_message=None,
                    tool_events=tuple(tool_events),
                    pending_approvals=tuple(pending_approvals),
                    tool_trace=tuple(tool_trace),
                )

        combined_reasoning = "\n\n".join(accumulated_reasoning) or None
        final_msg = self.db.add_message(
            session_id,
            "assistant",
            "Stopped after reaching the maximum tool-calling step limit.",
            reasoning_content=combined_reasoning,
            tool_trace=tool_trace or None,
        )
        await _emit(
            on_event,
            "assistant_message",
            {
                "session_id": session_id,
                "message_id": final_msg.id,
                "content": final_msg.content,
                "reasoning_content": combined_reasoning,
                "tool_trace": tool_trace,
            },
        )
        return TurnResult(
            session_id=session_id,
            status="completed",
            assistant_message=final_msg,
            tool_events=tuple(tool_events),
            pending_approvals=(),
            tool_trace=tuple(tool_trace),
        )

    def _get_approval_record(self, approval_id: str) -> ApprovalRecord:
        row = self.db.connection.execute(
            """
            SELECT id, audit_id, session_id, tool_name, arguments_json,
                   policy_tier, dry_run_preview, status, created_at, resolved_at
            FROM approvals
            WHERE id = ?
            """,
            (approval_id,),
        ).fetchone()
        if row is None:
            raise KeyError(f"Approval not found: {approval_id!r}")
        return self.db._row_to_approval(row)

    async def resolve_approval(
        self,
        approval_id: str,
        decision: Literal["approved", "denied"],
        *,
        approved_by: str = "user",
        on_event: EventCallback | None = None,
    ) -> ApprovalResolutionResult:
        """Resolve a pending approval and execute with dry_run=False if approved."""
        existing = self._get_approval_record(approval_id)
        if existing.status is not ApprovalStatus.PENDING:
            raise ValueError(
                f"Approval {approval_id!r} is already {existing.status.value!r}; cannot be resolved"
            )

        if decision == "denied":
            resolved = self.db.resolve_approval(
                approval_id,
                ApprovalStatus.DENIED,
                resolved_by=approved_by,
            )
            if resolved.session_id is not None:
                self.db.add_message(
                    resolved.session_id,
                    "assistant",
                    f"Tool call `{resolved.tool_name}` was denied by {approved_by}.",
                )
            await _emit(
                on_event,
                "approval_resolved",
                {
                    "approval_id": resolved.id,
                    "status": resolved.status.value,
                    "tool_name": resolved.tool_name,
                },
            )
            return ApprovalResolutionResult(approval=resolved, assistant_message=None)

        args = json.loads(existing.arguments_json)
        evaluation = self.policy.evaluate(existing.tool_name, args)
        if evaluation.decision is PolicyDecision.DENY:
            resolved = self.db.resolve_approval(
                approval_id,
                ApprovalStatus.DENIED,
                resolved_by="policy",
            )
            self.db.update_audit_result(existing.audit_id, error_text=evaluation.reason)
            raise ValueError(f"Policy denied approved execution: {evaluation.reason}")

        exec_args = {**args, "dry_run": False} if evaluation.tool_supports_dry_run else dict(args)
        t0 = time.monotonic()
        result_summary: str | None = None
        error_text: str | None = None
        try:
            tool_output = await self._execute_tool(existing.tool_name, exec_args)
            elapsed_ms = int((time.monotonic() - t0) * 1000)
            result_summary = _truncate_summary(tool_output)
        except Exception as exc:
            elapsed_ms = int((time.monotonic() - t0) * 1000)
            error_text = str(exc)
            tool_output = json.dumps({"ok": False, "error": error_text})

        resolved = self.db.resolve_approval(
            approval_id,
            ApprovalStatus.APPROVED,
            resolved_by=approved_by,
        )
        self.db.update_audit_result(
            existing.audit_id,
            result_summary=result_summary,
            error_text=error_text,
            duration_ms=elapsed_ms,
        )

        assistant_msg: MessageRecord | None = None
        if resolved.session_id is not None:
            try:
                wire_name = canonical_to_wire_name(resolved.tool_name)
            except ValueError:
                wire_name = resolved.tool_name
            self._append_tool_message(
                resolved.session_id,
                tool_call_id=f"approval_{resolved.id}",
                wire_name=wire_name,
                content=tool_output,
            )
            session = self._get_session(resolved.session_id)
            user_profile = self.db.get_user_profile()
            profile, resolved_effort = self.config.resolve_profile_and_effort(
                session.model_profile,
                user_default_reasoning_effort=user_profile.get("default_reasoning_effort"),
            )
            messages = self._build_openai_messages(resolved.session_id)
            messages.append(
                {
                    "role": "user",
                    "content": (
                        f"The user approved `{resolved.tool_name}` and it finished executing. "
                        "Summarize the execution outcome clearly based on the tool result."
                    ),
                }
            )
            llm_resp = await self._call_chat_completion(
                profile,
                messages,
                tools=None,
                reasoning_effort=resolved_effort,
            )
            if llm_resp.reasoning_content and llm_resp.reasoning_content.strip():
                r_text = llm_resp.reasoning_content.strip()
                await _emit(
                    on_event,
                    "reasoning_chunk",
                    {"session_id": resolved.session_id, "step": 0, "text": r_text},
                )
                await _emit(
                    on_event,
                    "reasoning_done",
                    {"session_id": resolved.session_id, "step": 0, "reasoning_content": r_text},
                )
            assistant_msg = self.db.add_message(
                resolved.session_id,
                "assistant",
                llm_resp.content,
                reasoning_content=llm_resp.reasoning_content,
            )

        await _emit(
            on_event,
            "approval_resolved",
            {
                "approval_id": resolved.id,
                "status": resolved.status.value,
                "tool_name": resolved.tool_name,
                "result_summary": result_summary,
                "error_text": error_text,
                "duration_ms": elapsed_ms,
            },
        )
        if assistant_msg is not None and resolved.session_id is not None:
            await _emit(
                on_event,
                "assistant_message",
                {
                    "session_id": resolved.session_id,
                    "message_id": assistant_msg.id,
                    "content": assistant_msg.content,
                    "reasoning_content": assistant_msg.reasoning_content,
                },
            )

        return ApprovalResolutionResult(
            approval=resolved,
            assistant_message=assistant_msg,
            result_summary=result_summary,
            error_text=error_text,
            duration_ms=elapsed_ms,
        )
