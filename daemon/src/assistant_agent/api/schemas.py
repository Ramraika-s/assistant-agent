"""Pydantic v2 HTTP and WebSocket schemas for assistant-agent daemon API."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class HealthResponse(BaseModel):
    status: str
    daemon_host: str
    daemon_port: int
    db_path: str
    llm_base_url: str
    llm_reachable: bool
    mcp_servers: dict[str, int]


class ModelProfileSummary(BaseModel):
    name: str
    model: str
    temperature: float
    top_p: float
    top_k: int
    min_p: float
    repeat_penalty: float
    presence_penalty: float
    reasoning_effort: Literal["low", "medium", "high"] | None = None
    enable_thinking: bool | None = None


class CreateSessionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=200)
    model_profile: str | None = None


class RenameSessionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=120)

    @field_validator("title")
    @classmethod
    def _strip_non_empty(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("title must not be empty or whitespace-only")
        return cleaned


class DeleteSessionResponse(BaseModel):
    deleted: bool
    session_id: str


class SessionResponse(BaseModel):
    id: str
    title: str
    model_profile: str
    created_at: str
    updated_at: str


class MessageResponse(BaseModel):
    id: str
    session_id: str
    role: str
    content: str
    reasoning_content: str | None = None
    tool_calls_json: str | None = None
    created_at: str


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    content: str = Field(min_length=1)
    model_profile: str | None = None


class ToolEventResponse(BaseModel):
    audit_id: str
    tool_name: str
    policy_tier: str
    decision: str
    approval_status: str | None = None
    result_summary: str | None = None
    error_text: str | None = None
    duration_ms: int | None = None


class ApprovalResponse(BaseModel):
    id: str
    audit_id: str
    session_id: str | None = None
    tool_name: str
    arguments_json: str
    policy_tier: str
    dry_run_preview: str | None = None
    status: str
    created_at: str
    resolved_at: str | None = None


class ChatResponse(BaseModel):
    session_id: str
    status: Literal["completed", "awaiting_approval"]
    assistant_message: MessageResponse | None = None
    tool_events: list[ToolEventResponse]
    pending_approvals: list[ApprovalResponse]


class ResolveApprovalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["approved", "denied"]
    approved_by: str = Field(default="user", min_length=1, max_length=64)


class ResolveApprovalResponse(BaseModel):
    approval: ApprovalResponse
    assistant_message: MessageResponse | None = None
    result_summary: str | None = None
    error_text: str | None = None
    duration_ms: int | None = None


class AuditEventResponse(BaseModel):
    id: str
    session_id: str | None = None
    tool_name: str
    arguments_json: str
    policy_tier: str
    decision: str
    dry_run_preview: str | None = None
    approval_status: str | None = None
    approved_by: str | None = None
    result_summary: str | None = None
    error_text: str | None = None
    duration_ms: int | None = None
    created_at: str


class VisionInspectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1, max_length=4096)
    prompt: str | None = Field(default=None, min_length=1, max_length=2000)
    dry_run: bool = False


class VisionInspectResponse(BaseModel):
    ok: bool
    status: Literal["completed", "approval_required", "preview"]
    policy_tier: str
    decision: str
    path: str
    mime_type: str
    size_bytes: int
    model_profile: str | None = None
    analysis: str | None = None
    usage: dict[str, Any] = Field(default_factory=dict)
    message: str | None = None
