"""Policy-gated bounded ReAct orchestrator for assistant-agent."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import inspect
import json
import logging
import re
import sys
import time
import unicodedata
import uuid
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from assistant_agent.browser import (
    BrowserDomainApprovalRequiredError,
    BrowserDomainBlockedError,
    BrowserPolicyStore,
    BrowserService,
    BrowserSubagentResult,
    BrowserSubagentRunState,
)
from assistant_agent.cloud import (
    CloudBudgetExceededError,
    CloudProviderRegistry,
    CloudRouter,
    CloudUnavailableError,
)
from assistant_agent.config import DaemonConfig, ModelProfile, PromptTier, ThinkingLevel
from assistant_agent.utils import is_cloud_model_id, is_web_llm_model_id, parse_web_llm_site

if TYPE_CHECKING:
    from assistant_agent.coding import (
        CheckpointStore,
        CodingCommandHistoryStore,
        CodingMode,
        CodingPolicyStore,
        CodingStagingManager,
        OrchestratorPolicyStore,
        PermissionMode,
    )
from assistant_agent.connectors import ConnectorRegistry
from assistant_agent.data_vault import (
    DataVault,
    DataVaultNotFoundError,
    DataVaultValidationError,
)
from assistant_agent.llm import (
    LLMResponse,
    LLMToolCall,
    LocalLLMClient,
    LocalToolCallJsonParseError,
    sanitize_messages_tool_calls,
    sanitize_tool_arguments_json,
)
from assistant_agent.llm.client import build_multimodal_user_content
from assistant_agent.mcp import (
    MCPHub,
    canonical_to_wire_name,
    normalize_tool_input_schema,
    wire_to_canonical_name,
)
from assistant_agent.mcp.custom_registry import RESERVED_SERVER_IDS, CustomMcpRegistry
from assistant_agent.memory import (
    MemoryManager,
    MemorySecretRejectedError,
    MemoryValidationError,
)
from assistant_agent.memory.dlp import redact_secrets
from assistant_agent.policy import (
    PolicyDecision,
    PolicyEngine,
    PolicyEvaluation,
    PolicyTier,
    normalize_local_tool_path_args,
    unredact_local_path,
)
from assistant_agent.security import (
    MAX_SEND_PIN_ATTEMPTS,
    SEND_PIN_LOCKOUT_SECONDS,
    ApprovalAlreadyConsumedError,
    ExternalSendDisabledError,
    InvalidSendPinError,
    PayloadIntegrityError,
    SendPinLockedError,
    build_payload_preview,
    compute_payload_sha256,
    verify_send_pin,
    wrap_untrusted_external_content,
)
from assistant_agent.skills import (
    MergedSkillsView,
    SkillDisabledError,
    SkillNotFoundError,
    SkillRegistry,
    SkillValidationError,
    render_agents_md_block,
)
from assistant_agent.storage import (
    ApprovalRecord,
    ApprovalStatus,
    Database,
    MessageRecord,
)
from assistant_agent.storage.db import CompactionRecord, SubagentBatchRecord, SubagentRunRecord
from assistant_agent.vision import (
    DEFAULT_VISION_PROMPT,
    MAX_IMAGE_BYTES,
    VisionInspector,
    verify_image_magic_bytes,
)
from assistant_agent.vision.inspector import (
    SUPPORTED_IMAGE_MIME_TYPES,
    resolve_vision_image_path,
)
from assistant_agent.web_llm.registry import WebLlmSiteId

from .activity import classify_activity, extract_target_resource
from .compaction import (
    CompactionOutcome,
    ContextUsage,
    compact_session,
    compute_context_usage,
    estimate_effective_context_tokens,
    get_auto_compact_threshold,
    prune_bulky_tool_outputs,
    slice_messages_after_compaction,
)
from .prompt_registry import PromptRegistry, resolve_default_prompts_dir
from .prompts import (
    DEFAULT_PROMPT_SECTIONS,
    PromptTarget,
    compose_static_core_from_registry,
    compose_system_prompt,
    compose_system_prompt_from_registry,
    format_jit_micro_rules_block,
    format_priority_connectors_block,
    format_runtime_context_block,
    format_web_llm_priority_hint,
    resolve_prompt_target,
)

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = compose_system_prompt(DEFAULT_PROMPT_SECTIONS)

BASE_TOOL_NAMESPACES: frozenset[str] = frozenset({"memory", "skills"})
ALWAYS_ON_NAMESPACES: frozenset[str] = frozenset(
    {"tools", "skills", "memory", "data", "cloud", "subagent"}
)
COMPACT_MAX_ACTIVE_EXTERNAL_NAMESPACES = 2
MAX_TOOLS_ACTIVATE_SERVERS = 3
MAX_LOCAL_TOOL_JSON_PARSE_RETRIES = 2


def _builtin_tool(
    name: str,
    description: str,
    parameters: dict[str, Any],
) -> dict[str, Any]:
    """Build a strict normalized OpenAI function schema for a daemon built-in tool."""
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": normalize_tool_input_schema(parameters),
        },
    }


TOOLS_ACTIVATE_TOOL_SCHEMA: dict[str, Any] = _builtin_tool(
    "tools__activate",
    (
        "Load executable toolsets (NOT skills) from the catalog for the current turn via "
        '`servers=[...]` (exact namespace names) or `query="..."` (lexical search). '
        "Never call for already-active servers."
    ),
    {
        "type": "object",
        "properties": {
            "servers": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "1 to 3 exact server/namespace names from the catalog "
                    "(e.g. ['google'], ['github', 'dev_ops'], ['data'], ['vision'])."
                ),
            },
            "query": {
                "type": "string",
                "description": (
                    "Optional lexical search keyword (e.g. 'screenshot', 'email', 'git', 'disk') "
                    "to match inactive toolsets from the catalog."
                ),
            },
        },
    },
)

VISION_INSPECT_TOOL_SCHEMA: dict[str, Any] = _builtin_tool(
    "vision__inspect_image",
    (
        "Inspect a local PNG, JPEG, or WEBP image (such as a captured screenshot) "
        "using the local multimodal vision model. Do NOT use for plain text or code files."
    ),
    {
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
)

MEMORY_TOOL_SCHEMAS: tuple[dict[str, Any], ...] = (
    _builtin_tool(
        "memory__search",
        "Search persisted local AI memories using hybrid keyword and vector similarity.",
        {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search query text."},
                "memory_type": {
                    "type": "string",
                    "enum": ["core", "semantic", "episodic", "procedural"],
                    "description": "Optional memory layer filter.",
                },
                "limit": {
                    "type": "integer",
                    "description": "Maximum results (1..10, default 5).",
                },
            },
            "required": ["query"],
        },
    ),
    _builtin_tool(
        "memory__save",
        (
            "Save a user preference, fact, or workflow rule into local AI memory "
            "(secrets are blocked by DLP)."
        ),
        {
            "type": "object",
            "properties": {
                "content": {
                    "type": "string",
                    "description": "Concise 3..600 char fact, preference, or rule to remember.",
                },
                "memory_type": {
                    "type": "string",
                    "enum": ["core", "semantic", "procedural"],
                    "description": "Memory layer (default 'semantic').",
                },
                "tags": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional short lowercase tags.",
                },
                "importance": {
                    "type": "integer",
                    "description": "Importance 1..5 (default 3).",
                },
            },
            "required": ["content"],
        },
    ),
    _builtin_tool(
        "memory__forget",
        "Forget persisted local AI memories matching a query.",
        {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Text or topic to forget."},
                "memory_type": {
                    "type": "string",
                    "enum": ["core", "semantic", "episodic", "procedural"],
                    "description": "Optional memory layer filter.",
                },
                "limit": {
                    "type": "integer",
                    "description": "Maximum memories to remove (default 3).",
                },
            },
            "required": ["query"],
        },
    ),
)

SKILL_TOOL_SCHEMAS: tuple[dict[str, Any], ...] = (
    _builtin_tool(
        "skills__load",
        (
            "Load an optional system or trusted workspace SKILL.md guide by slug, "
            "returning instructions and readable resource paths. Never required to run tools."
        ),
        {
            "type": "object",
            "properties": {
                "slug": {
                    "type": "string",
                    "description": "Kebab-case slug of the skill to load (e.g. 'fedora-ops').",
                },
            },
            "required": ["slug"],
        },
    ),
    _builtin_tool(
        "skills__read_resource",
        (
            "Read a UTF-8 text resource inside an enabled skill directory "
            "(references/, scripts/, or sibling .md files). Read-only; never executes scripts."
        ),
        {
            "type": "object",
            "properties": {
                "slug": {
                    "type": "string",
                    "description": "Kebab-case slug of the skill.",
                },
                "path": {
                    "type": "string",
                    "description": (
                        "Relative path inside the skill directory "
                        "(e.g. 'references/guide.md', 'scripts/check.sh', or 'notes.md')."
                    ),
                },
            },
            "required": ["slug", "path"],
        },
    ),
)

DATA_TOOL_SCHEMAS: tuple[dict[str, Any], ...] = (
    _builtin_tool(
        "data__list",
        (
            "List indexed files in the curated local data/ knowledge vault. "
            "Do NOT use for coding workspaces (use coding__*) or ~/Documents (use files_rag__*)."
        ),
        {
            "type": "object",
            "properties": {
                "category": {
                    "type": "string",
                    "description": "Optional subfolder category (pdfs, docs, files, images).",
                },
                "query": {
                    "type": "string",
                    "description": "Optional substring filter on filename or path.",
                },
                "limit": {
                    "type": "integer",
                    "description": "Maximum files to return (1..200, default 50).",
                },
            },
        },
    ),
    _builtin_tool(
        "data__search",
        (
            "Search personal PDFs, DOCX, Excel, CSV, Markdown, and images in the data/ vault "
            "using hybrid FTS5 and local vector similarity."
        ),
        {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search query text."},
                "category": {
                    "type": "string",
                    "description": (
                        "Optional subfolder category filter (pdfs, docs, files, images)."
                    ),
                },
                "limit": {
                    "type": "integer",
                    "description": "Maximum hits to return (1..20, default 6).",
                },
            },
            "required": ["query"],
        },
    ),
    _builtin_tool(
        "data__read",
        (
            "Read bounded extracted Markdown text (or image metadata) for a file in the data/ "
            "vault. Do NOT use for software project files (use coding__code_read)."
        ),
        {
            "type": "object",
            "properties": {
                "rel_path": {
                    "type": "string",
                    "description": "Relative path inside data/ (e.g. 'pdfs/manual.pdf').",
                },
                "offset": {
                    "type": "integer",
                    "description": "Character offset to start reading from (default 0).",
                },
                "max_chars": {
                    "type": "integer",
                    "description": "Maximum characters to return (default 12000).",
                },
            },
            "required": ["rel_path"],
        },
    ),
)

BROWSER_TOOL_SCHEMAS: tuple[dict[str, Any], ...] = (
    _builtin_tool(
        "browser__run_task",
        (
            "Preferred for multi-step interactive or JS-rendered web tasks via the isolated "
            "BrowserSubagent (domain allowlists, 25-step checkpoint, vision-on-demand). "
            "Do NOT use for plain static lookups (use web_search)."
        ),
        {
            "type": "object",
            "properties": {
                "task": {
                    "type": "string",
                    "description": "Clear browser goal and expected result.",
                },
                "url": {
                    "type": "string",
                    "description": "Optional starting public http:// or https:// URL.",
                },
                "max_steps": {
                    "type": "integer",
                    "description": "Optional step checkpoint override (default 25).",
                },
            },
            "required": ["task"],
        },
    ),
    _builtin_tool(
        "browser__open",
        (
            "Open a public http(s) URL in the isolated browser "
            "(defaults to wait_until='domcontentloaded'). "
            "Use web_search__fetch_page for simple static pages."
        ),
        {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "Public http:// or https:// URL."},
                "wait_until": {
                    "type": "string",
                    "enum": ["domcontentloaded", "load"],
                    "description": "Navigation readiness event (default 'domcontentloaded').",
                },
            },
            "required": ["url"],
        },
    ),
    _builtin_tool(
        "browser__snapshot",
        "Capture an interactive accessibility snapshot (@eN element refs) of the active tab.",
        {
            "type": "object",
            "properties": {
                "interactive": {
                    "type": "boolean",
                    "description": "If true, include only interactive elements (default true).",
                },
                "compact": {
                    "type": "boolean",
                    "description": "If true, omit verbose empty structural wrappers.",
                },
                "delta": {
                    "type": "boolean",
                    "description": "If true, return only changes since the previous snapshot.",
                },
                "selector": {
                    "type": "string",
                    "description": "Optional CSS selector to scope the snapshot subtree.",
                },
                "depth": {
                    "type": "integer",
                    "description": "Optional maximum accessibility tree depth.",
                },
            },
        },
    ),
    _builtin_tool(
        "browser__read",
        "Extract clean Markdown/text from the active tab or a public http(s) URL.",
        {
            "type": "object",
            "properties": {
                "url": {
                    "type": "string",
                    "description": "Optional public http(s) URL to open before reading.",
                },
                "filter_text": {
                    "type": "string",
                    "description": "Optional substring filter to return matching sections only.",
                },
                "outline": {
                    "type": "boolean",
                    "description": "If true, return heading outline instead of full body.",
                },
            },
        },
    ),
    _builtin_tool(
        "browser__act",
        (
            "Perform a single interactive browser action (click, fill, type, press, select, "
            "hover, scroll, wait, upload, pdf, tabs). Requires Tier 1 approval."
        ),
        {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": [
                        "click",
                        "fill",
                        "type",
                        "press",
                        "select",
                        "hover",
                        "scroll",
                        "wait",
                        "upload",
                        "pdf",
                        "tabs",
                    ],
                    "description": "Interactive browser action to execute.",
                },
                "ref": {
                    "type": "string",
                    "description": "Target element ref from browser__snapshot (e.g. '@e3').",
                },
                "text": {
                    "type": "string",
                    "description": "Text to fill or type for 'fill'/'type' actions.",
                },
                "key": {
                    "type": "string",
                    "description": "Key name for 'press' (e.g. 'Enter', 'Tab', 'Escape').",
                },
                "value": {
                    "anyOf": [
                        {"type": "string"},
                        {"type": "array", "items": {"type": "string"}},
                    ],
                    "description": "Option value (or list of values) for 'select'.",
                },
                "submit": {
                    "type": "boolean",
                    "description": "If true, press Enter to submit after 'fill'/'type'.",
                },
                "direction": {
                    "type": "string",
                    "enum": ["up", "down", "left", "right"],
                    "description": "Scroll direction for 'scroll' action.",
                },
                "pixels": {
                    "type": "integer",
                    "description": "Scroll distance in pixels for 'scroll' action.",
                },
                "files": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Local file paths to upload for 'upload' action.",
                },
                "path": {
                    "type": "string",
                    "description": "Output file path for 'pdf' export.",
                },
                "tab_action": {
                    "type": "string",
                    "enum": ["list", "new", "switch", "close"],
                    "description": "Sub-action when action='tabs'.",
                },
                "target": {
                    "type": "string",
                    "description": "Tab ID/index for 'tabs' switch/close operations.",
                },
                "url": {
                    "type": "string",
                    "description": "Public http(s) URL when opening a new tab.",
                },
                "wait_ms": {
                    "type": "integer",
                    "description": "Duration in milliseconds for 'wait' action.",
                },
            },
            "required": ["action"],
        },
    ),
    _builtin_tool(
        "browser__inspect",
        "Inspect browser diagnostics (console, errors, network, a11y, vitals, url, title).",
        {
            "type": "object",
            "properties": {
                "kind": {
                    "type": "string",
                    "enum": ["console", "errors", "network", "a11y", "vitals", "url", "title"],
                    "description": "Diagnostic category to inspect.",
                },
                "clear": {
                    "type": "boolean",
                    "description": (
                        "If true, clear buffered console/error/network entries after reading."
                    ),
                },
                "filter_pattern": {
                    "type": "string",
                    "description": "Optional substring filter applied to diagnostic entries.",
                },
            },
            "required": ["kind"],
        },
    ),
    _builtin_tool(
        "browser__screenshot",
        "Capture a browser screenshot (annotated with @eN element refs by default).",
        {
            "type": "object",
            "properties": {
                "annotate": {
                    "type": "boolean",
                    "description": "If true, overlay @eN interactive element refs (default true).",
                },
                "full_page": {
                    "type": "boolean",
                    "description": "If true, capture full scrollable page instead of viewport.",
                },
                "selector": {
                    "type": "string",
                    "description": "Optional CSS selector to capture a single element.",
                },
            },
        },
    ),
    _builtin_tool(
        "browser__close",
        "Close the active isolated browser session cleanly.",
        {
            "type": "object",
            "properties": {
                "close_all": {
                    "type": "boolean",
                    "description": "If true, close all open isolated browser sessions.",
                },
            },
        },
    ),
)

CLOUD_TOOL_SCHEMAS: tuple[dict[str, Any], ...] = (
    _builtin_tool(
        "cloud__consult",
        (
            "Consult a configured cloud LLM for hard reasoning, coding, or synthesis tasks "
            "(enforces secret DLP, Free-first -> Paid spillover, rate limits, and budgets)."
        ),
        {
            "type": "object",
            "properties": {
                "task": {
                    "type": "string",
                    "description": "Clear statement of the question, problem, or task.",
                },
                "context": {
                    "type": "string",
                    "description": (
                        "Optional concise, self-contained, secret-free context (code, logs, "
                        "or facts; DLP-scrubbed before egress)."
                    ),
                },
                "prefer_pool": {
                    "type": "string",
                    "enum": ["auto", "free", "paid"],
                    "default": "auto",
                    "description": (
                        "Pool preference (default 'auto': free-first with paid spillover)."
                    ),
                },
                "max_tokens": {
                    "type": "integer",
                    "description": "Optional max output tokens for the cloud reply.",
                },
            },
            "required": ["task"],
        },
    ),
    _builtin_tool(
        "cloud__status",
        (
            "Inspect configured cloud providers, model health/circuit-breaker states, "
            "rate limits, and Free/Paid daily budget usage."
        ),
        {"type": "object", "properties": {}},
    ),
)

SUBAGENT_DELEGATE_TOOL_SCHEMA: dict[str, Any] = _builtin_tool(
    "subagent__delegate",
    (
        "Delegate 1 to 8 independent subtasks to parallel bounded subagents (max_depth=1). "
        "At most 4 run concurrently; specify exact connector namespaces for each task."
    ),
    {
        "type": "object",
        "properties": {
            "tasks": {
                "type": "array",
                "minItems": 1,
                "maxItems": 8,
                "description": "1 to 8 independent subtasks to run in parallel bounded subagents.",
                "items": {
                    "type": "object",
                    "properties": {
                        "role": {
                            "type": "string",
                            "description": "Short 2-5 word role title (e.g. 'Gmail Analyst').",
                        },
                        "goal": {
                            "type": "string",
                            "description": "Clear, self-contained goal and expected output.",
                        },
                        "context": {
                            "type": "string",
                            "description": "Optional relevant context for this subtask.",
                        },
                        "connectors": {
                            "type": "array",
                            "items": {
                                "type": "string",
                                "enum": [
                                    "coding",
                                    "google",
                                    "github",
                                    "browser",
                                    "dev_ops",
                                    "fedora_sys",
                                    "web_search",
                                    "files_rag",
                                    "data",
                                    "kde_wayland",
                                ],
                            },
                            "description": (
                                "Optional connector namespaces to pre-load "
                                "(do NOT add 'vision' or 'cloud'; use require_vision/prefer_cloud)."
                            ),
                        },
                        "require_vision": {
                            "type": "boolean",
                            "description": (
                                "True to route to a vision-capable model automatically "
                                "(do NOT add 'vision' to connectors)."
                            ),
                        },
                        "prefer_cloud": {
                            "type": "boolean",
                            "description": (
                                "Prefer cloud workers when healthy (default true; "
                                "do NOT add 'cloud' to connectors)."
                            ),
                        },
                    },
                    "required": ["role", "goal"],
                },
            },
        },
        "required": ["tasks"],
    },
)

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
    status: Literal["completed", "awaiting_approval", "paused"]
    assistant_message: MessageRecord | None
    tool_events: tuple[ToolEvent, ...]
    pending_approvals: tuple[ApprovalRecord, ...]
    tool_trace: tuple[dict[str, Any], ...] = ()
    compaction: CompactionOutcome | None = None
    connector_warnings: tuple[str, ...] = ()
    subagent_batches: tuple[tuple[SubagentBatchRecord, tuple[SubagentRunRecord, ...]], ...] = ()
    pause_reason: str | None = None


@dataclass(frozen=True, slots=True)
class ApprovalResolutionResult:
    """Outcome of approving or denying a pending tool approval."""

    approval: ApprovalRecord
    assistant_message: MessageRecord | None
    result_summary: str | None = None
    error_text: str | None = None
    duration_ms: int | None = None
    status: Literal["completed", "awaiting_approval"] = "completed"
    pending_approvals: tuple[ApprovalRecord, ...] = ()
    tool_trace: tuple[dict[str, Any], ...] = ()
    batch_id: str | None = None
    batch_status: str | None = None
    batch_remaining_approvals: int | None = None
    subagent_batches: tuple[tuple[SubagentBatchRecord, tuple[SubagentRunRecord, ...]], ...] = ()


def _truncate_summary(text: str, limit: int = 1000) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + "... [truncated]"


_MUTATING_WORKSPACE_TOOLS = frozenset(
    {
        "coding.code_write",
        "coding.code_edit",
        "coding.code_mkdir",
        "files_rag.write_or_edit_file",
    }
)


def _canonical_args_hash(args: Any) -> str:
    try:
        serialized = json.dumps(args, sort_keys=True, separators=(",", ":"), default=str)
    except (TypeError, ValueError):
        serialized = repr(args)
    return hashlib.sha256(serialized.encode("utf-8", errors="replace")).hexdigest()[:16]


def _normalize_error_signature(raw_error: str) -> str:
    collapsed = " ".join((raw_error or "").strip().split())
    return collapsed[:200] if collapsed else "unknown_error"


def _inspect_tool_outcome(
    canonical_name: str,
    raw_output: str,
    *,
    raised_error: str | None = None,
) -> tuple[bool, str]:
    """Return (is_failure, error_signature) for a completed or failed tool invocation."""
    if raised_error is not None:
        return True, _normalize_error_signature(raised_error)
    parsed: Any = None
    if raw_output:
        try:
            parsed = json.loads(raw_output)
        except (TypeError, ValueError):
            parsed = None
    if isinstance(parsed, Mapping):
        if parsed.get("ok") is False:
            err_msg = str(
                parsed.get("error")
                or parsed.get("detail")
                or parsed.get("message")
                or parsed.get("reason")
                or parsed.get("stderr")
                or raw_output
            )
            return True, _normalize_error_signature(err_msg)
        exit_code = parsed.get("exit_code")
        if (
            canonical_name == "coding.code_run"
            and isinstance(exit_code, int)
            and not isinstance(exit_code, bool)
            and exit_code != 0
        ):
            err_msg = str(
                parsed.get("stderr")
                or parsed.get("error")
                or parsed.get("stdout")
                or f"exit_code={exit_code}"
            )
            return True, _normalize_error_signature(f"exit={exit_code}: {err_msg}")
    return False, ""


class _DoomLoopTracker:
    """Detects consecutive identical failing loops or A->B->A->B failure oscillations."""

    NUDGE_THRESHOLD = 4
    SOFT_STOP_THRESHOLD = 6

    def __init__(self) -> None:
        self.workspace_mutation_counter = 0
        self._last_output_hash_by_cmd: dict[str, str] = {}
        self._failure_streak: list[tuple[str, str, str, int]] = []
        self._nudge_sent_for_loop: tuple[str, str, str, int] | None = None

    def record(
        self,
        *,
        tool_name: str,
        args: Any,
        is_failure: bool,
        error_signature: str = "",
        output_text: str = "",
    ) -> Literal["ok", "nudge", "soft_stop"]:
        args_hash = _canonical_args_hash(args)
        if not is_failure:
            if tool_name in _MUTATING_WORKSPACE_TOOLS:
                self.workspace_mutation_counter += 1
            elif tool_name == "coding.code_run":
                cmd_key = args_hash
                out_hash = hashlib.sha256(
                    (output_text or "").encode("utf-8", errors="replace")
                ).hexdigest()[:16]
                prev_hash = self._last_output_hash_by_cmd.get(cmd_key)
                self._last_output_hash_by_cmd[cmd_key] = out_hash
                if prev_hash is None or prev_hash != out_hash:
                    self.workspace_mutation_counter += 1
            self._failure_streak.clear()
            self._nudge_sent_for_loop = None
            return "ok"

        err_sig = _normalize_error_signature(error_signature)
        mut = self.workspace_mutation_counter
        entry = (tool_name, args_hash, err_sig, mut)
        if self._failure_streak and self._failure_streak[-1][3] != mut:
            self._failure_streak.clear()
            self._nudge_sent_for_loop = None
        self._failure_streak.append(entry)
        if len(self._failure_streak) > 12:
            self._failure_streak = self._failure_streak[-12:]

        streak = self._failure_streak
        n = len(streak)

        # 1. Identical consecutive failures (4 -> nudge, 6 -> soft_stop)
        if n >= self.SOFT_STOP_THRESHOLD and len(set(streak[-self.SOFT_STOP_THRESHOLD :])) == 1:
            return "soft_stop"
        if n >= self.NUDGE_THRESHOLD and len(set(streak[-self.NUDGE_THRESHOLD :])) == 1:
            if self._nudge_sent_for_loop != entry:
                self._nudge_sent_for_loop = entry
                return "nudge"
            return "ok"

        # 2. A -> B -> A -> B oscillation with identical errors and zero progress
        if (
            n >= self.SOFT_STOP_THRESHOLD
            and streak[-6] == streak[-4] == streak[-2]
            and streak[-5] == streak[-3] == streak[-1]
            and streak[-6] != streak[-5]
        ):
            return "soft_stop"
        if (
            n >= self.NUDGE_THRESHOLD
            and streak[-4] == streak[-2]
            and streak[-3] == streak[-1]
            and streak[-4] != streak[-3]
            and self._nudge_sent_for_loop != entry
        ):
            self._nudge_sent_for_loop = entry
            return "nudge"
        return "ok"


def _redact_audit_value(value: Any, extra_secrets: Sequence[str] = ()) -> Any:
    if isinstance(value, str):
        return redact_secrets(value, extra_secrets=extra_secrets)
    if isinstance(value, Mapping):
        return {
            str(k): _redact_audit_value(v, extra_secrets=extra_secrets) for k, v in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_redact_audit_value(item, extra_secrets=extra_secrets) for item in value]
    return value


_GITHUB_WRITE_TOOLS = frozenset(
    {
        "github.create_issue",
        "github.create_comment",
        "github.create_pr",
        "github.merge_pr",
    }
)


def _google_service_for_tool(canonical_name: str) -> str | None:
    if not canonical_name.startswith("google."):
        return None
    short = canonical_name.split(".", 1)[1]
    if short.startswith("gmail_"):
        return "gmail"
    if short.startswith("calendar_"):
        return "calendar"
    if short.startswith("drive_"):
        return "drive"
    return None


def _parse_tool_arguments(raw: str) -> tuple[dict[str, Any] | None, str | None]:
    try:
        parsed = json.loads(raw) if raw.strip() else {}
    except json.JSONDecodeError as exc:
        return None, f"Invalid JSON tool arguments: {exc}"
    if not isinstance(parsed, dict):
        return None, "Tool arguments JSON must decode to an object"
    return parsed, None


_DISCOVERY_KEYWORD_SYNONYMS: dict[str, tuple[str, ...]] = {
    "email": ("google", "gmail"),
    "mail": ("google", "gmail"),
    "inbox": ("google", "gmail"),
    "gmail": ("google", "gmail"),
    "calendar": ("google", "calendar"),
    "event": ("google", "calendar"),
    "drive": ("google", "drive"),
    "repo": ("github", "git"),
    "repos": ("github", "git"),
    "issue": ("github",),
    "issues": ("github",),
    "pr": ("github",),
    "pull": ("github",),
    "ci": ("github",),
    "github": ("github",),
    "screenshot": ("kde_wayland", "vision"),
    "image": ("vision", "data"),
    "photo": ("vision",),
    "audio": ("kde_wayland",),
    "volume": ("kde_wayland",),
    "clipboard": ("kde_wayland",),
    "notify": ("kde_wayland",),
    "browser": ("browser",),
    "webpage": ("browser", "web_search"),
    "web": ("web_search", "browser"),
    "search": ("web_search", "files_rag", "data"),
    "git": ("dev_ops",),
    "podman": ("dev_ops",),
    "container": ("dev_ops",),
    "disk": ("fedora_sys",),
    "systemd": ("fedora_sys",),
    "service": ("fedora_sys",),
    "journal": ("fedora_sys",),
    "dnf": ("fedora_sys",),
    "time": ("fedora_sys",),
    "date": ("fedora_sys",),
    "file": ("files_rag", "data"),
    "files": ("files_rag", "data"),
    "pdf": ("data", "files_rag"),
    "vault": ("data",),
    "cloud": ("cloud",),
    "consult": ("cloud",),
    "reasoning": ("cloud",),
    "code": ("coding",),
    "coding": ("coding",),
    "scaffold": ("coding",),
    "build": ("coding",),
    "compile": ("coding",),
    "server": ("coding",),
    "dev": ("coding", "dev_ops"),
    "mkdir": ("coding",),
    "grep": ("coding",),
    "glob": ("coding",),
    "edit": ("coding",),
    "write": ("coding",),
    "nextjs": ("coding",),
    "vite": ("coding",),
    "npm": ("coding",),
    "npx": ("coding",),
    "cargo": ("coding",),
    "pytest": ("coding",),
}


_EMAIL_ADDRESS_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_ANGLE_EMAIL_RE = re.compile(r"^[^<>]+\s+<([^<>\s]+)>$")
_WEB_LLM_MENTION_RE = re.compile(
    r"(?:^|(?<=\s))@web_llm(?::(gemini|chatgpt))?(?=$|[\s.,;:!?)\]])",
    re.IGNORECASE,
)
_INLINE_CONNECTOR_MENTION_RE = re.compile(
    r"(?:^|(?<=\s))@([a-zA-Z0-9_-]+)(?::[^\s.,;:!?)\]]+)?(?=$|[\s.,;:!?)\]])"
)
_BUILTIN_CONNECTOR_TOKENS: frozenset[str] = frozenset(
    {
        "google",
        "github",
        "dev_ops",
        "files_rag",
        "coding",
        "browser",
        "fedora_sys",
        "kde_wayland",
        "web_search",
        "web",
        "data",
        "memory",
        "cloud",
        "file",
    }
)
_DIVIDER_PUNCT_CHARS = frozenset({"-", "=", "_", "*", "~", "#"})
_COLLAPSE_PUNCT_SET = frozenset({"?", "!", "…", ".", "·"})


def _parse_web_llm_mentions(
    user_content: str,
    connectors: Sequence[str] | None,
) -> tuple[bool, WebLlmSiteId | None, list[str], list[dict[str, Any]]]:
    """Extract @web_llm / @web_llm:<site> tags from connectors and user text."""
    prefer_web_llm = False
    preferred_site: WebLlmSiteId | None = None
    remaining: list[str] = []
    resolved_items: list[dict[str, Any]] = []
    seen_mentions: set[str] = set()

    def _record_tag(site_raw: str | None) -> None:
        nonlocal prefer_web_llm, preferred_site
        prefer_web_llm = True
        site_val: WebLlmSiteId | None = None
        if site_raw:
            low = site_raw.strip().lower()
            if low == "gemini":
                site_val = "gemini"
            elif low == "chatgpt":
                site_val = "chatgpt"
        if site_val is not None:
            preferred_site = site_val
        mention = f"@web_llm:{site_val}" if site_val else "@web_llm"
        if mention not in seen_mentions:
            seen_mentions.add(mention)
            resolved_items.append({"connector": mention, "kind": "builtin", "ok": True})

    for raw in connectors or ():
        if not isinstance(raw, str):
            continue
        tok = raw.strip().lstrip("@").lower()
        if tok == "web_llm":
            _record_tag(None)
            continue
        if parse_web_llm_site(tok) is not None:
            sub = parse_web_llm_site(tok) or ""
            if sub in {"gemini", "chatgpt"}:
                _record_tag(sub)
                continue
        remaining.append(raw)

    for match in _WEB_LLM_MENTION_RE.finditer(user_content or ""):
        _record_tag(match.group(1))

    return prefer_web_llm, preferred_site, remaining, resolved_items


def _has_other_connector_mentions(
    user_content: str,
    *,
    known_servers: Iterable[str] = (),
    ignored_tokens: Iterable[str] = ("web_llm",),
) -> bool:
    """Return True if user_content contains @connector mentions outside ignored_tokens."""
    ignored = {str(t).strip().lstrip("@").lower() for t in ignored_tokens if str(t).strip()}
    allowed = (
        _BUILTIN_CONNECTOR_TOKENS
        | {str(s).strip().lstrip("@").lower() for s in known_servers if str(s).strip()}
    ) - ignored
    for match in _INLINE_CONNECTOR_MENTION_RE.finditer(user_content or ""):
        token = match.group(1).strip().lower()
        if token in ignored:
            continue
        if token in allowed:
            return True
    return False


def _clean_web_llm_prompt(user_content: str) -> str:
    """Remove @web_llm tags from user text while preserving multiline structure."""
    stripped_lines: list[str] = []
    for line in (user_content or "").replace("\r\n", "\n").split("\n"):
        cleaned = _WEB_LLM_MENTION_RE.sub("", line)
        cleaned = re.sub(r"[ \t]{2,}", " ", cleaned).strip()
        if cleaned:
            stripped_lines.append(cleaned)
    result = "\n".join(stripped_lines).strip()
    return result or (user_content or "").strip()


class _BrowserPauseRequired(Exception):
    def __init__(
        self,
        *,
        state: BrowserSubagentRunState,
        result: BrowserSubagentResult,
    ) -> None:
        self.state = state
        self.result = result
        super().__init__(result.summary)


class _BrowserDirectDomainPauseRequired(Exception):
    def __init__(
        self,
        *,
        canonical_name: str,
        arguments: dict[str, Any],
        exc: BrowserDomainApprovalRequiredError,
    ) -> None:
        self.canonical_name = canonical_name
        self.arguments = dict(arguments)
        self.exc = exc
        super().__init__(str(exc))


_BROWSER_MENTION_RE = re.compile(
    r"(?:^|(?<=\s))@browser(?=$|[\s.,;:!?)\]])",
    re.IGNORECASE,
)


def _has_browser_mention(user_content: str, connectors: Sequence[str] | None) -> bool:
    for raw in connectors or ():
        if isinstance(raw, str) and raw.strip().lstrip("@").lower() == "browser":
            return True
    return bool(_BROWSER_MENTION_RE.search(user_content or ""))


def _clean_browser_prompt(user_content: str) -> str:
    stripped_lines: list[str] = []
    for line in (user_content or "").replace("\r\n", "\n").split("\n"):
        cleaned = _BROWSER_MENTION_RE.sub("", line)
        cleaned = re.sub(r"[ \t]{2,}", " ", cleaned).strip()
        if cleaned:
            stripped_lines.append(cleaned)
    result = "\n".join(stripped_lines).strip()
    return result or (user_content or "").strip()


def _format_web_llm_followup_context(
    messages: Sequence[MessageRecord],
    *,
    exclude_message_id: str | None,
) -> str | None:
    """Format concise recent user/assistant turns for Solo @web_llm follow-ups."""
    prior: list[str] = []
    for msg in messages:
        if exclude_message_id is not None and msg.id == exclude_message_id:
            continue
        if msg.role not in {"user", "assistant"}:
            continue
        if msg.role == "assistant" and msg.tool_calls_json and not (msg.content or "").strip():
            continue
        text = (msg.content or "").strip()
        if not text:
            continue
        prior.append(f"{msg.role}: {text[:800]}")
    if not prior:
        return None
    return "\n".join(prior[-6:])


def _is_uniform_markdown_divider(chars: list[str]) -> bool:
    unique = set(chars)
    return len(unique) == 1 and next(iter(unique)) in _DIVIDER_PUNCT_CHARS


def _script_family(ch: str) -> str | None:
    if ord(ch) <= 127 or not unicodedata.category(ch).startswith("L"):
        return None
    first_word = unicodedata.name(ch, "").split(" ", 1)[0]
    if not first_word or first_word == "LATIN":
        return None
    if first_word in {"CJK", "HIRAGANA", "KATAKANA"}:
        return "CJK_JP"
    return first_word


def _find_token_collapse_issue(text: str) -> str | None:
    """Detect extreme punctuation/ellipsis floods or mixed-script token collapse."""
    if not text:
        return None

    punct_run: list[str] = []
    collapse_run: list[str] = []
    scripts: set[str] = set()
    q_or_bang_count = 0

    for ch in text:
        cat = unicodedata.category(ch)
        if cat and cat[0] in ("P", "S"):
            punct_run.append(ch)
        else:
            if len(punct_run) >= 10 and not _is_uniform_markdown_divider(punct_run):
                return f"extreme punctuation/symbol flood ({len(punct_run)} consecutive chars)"
            punct_run.clear()

        if ch in _COLLAPSE_PUNCT_SET:
            collapse_run.append(ch)
        else:
            if (
                len(collapse_run) >= 6
                and len(set(collapse_run)) >= 2
                and any(c in {"?", "!", "…"} for c in collapse_run)
            ):
                return (
                    f"repeated punctuation/ellipsis burst ({len(collapse_run)} consecutive chars)"
                )
            collapse_run.clear()

        if ch in {"?", "!"}:
            q_or_bang_count += 1
        fam = _script_family(ch)
        if fam is not None:
            scripts.add(fam)

    if len(punct_run) >= 10 and not _is_uniform_markdown_divider(punct_run):
        return f"extreme punctuation/symbol flood ({len(punct_run)} consecutive chars)"
    if (
        len(collapse_run) >= 6
        and len(set(collapse_run)) >= 2
        and any(c in {"?", "!", "…"} for c in collapse_run)
    ):
        return f"repeated punctuation/ellipsis burst ({len(collapse_run)} consecutive chars)"

    if len(scripts) >= 3 or (len(scripts) >= 2 and q_or_bang_count >= 4):
        return f"mixed-script garbage burst ({', '.join(sorted(scripts))})"
    return None


def _iter_string_fields(value: Any, prefix: str = "") -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    if isinstance(value, str):
        out.append((prefix or "value", value))
    elif isinstance(value, Mapping):
        for k, v in value.items():
            key_path = f"{prefix}.{k}" if prefix else str(k)
            out.extend(_iter_string_fields(v, key_path))
    elif isinstance(value, (list, tuple)):
        for idx, item in enumerate(value):
            out.extend(_iter_string_fields(item, f"{prefix}[{idx}]"))
    return out


def _validate_single_email_recipient(raw_item: str) -> bool:
    item = raw_item.strip()
    if not item:
        return False
    angle_match = _ANGLE_EMAIL_RE.match(item)
    addr = angle_match.group(1) if angle_match is not None else item
    return bool(_EMAIL_ADDRESS_RE.fullmatch(addr))


def _validate_write_tool_arguments(
    canonical_name: str,
    arguments: Mapping[str, Any],
) -> str | None:
    """Validate Gmail recipients and detect token-collapse corruption before write approvals."""
    if not (canonical_name.startswith("google.") or canonical_name.startswith("github.")):
        return None

    if canonical_name.startswith("google.gmail_"):
        for field_name in ("to", "cc", "bcc"):
            if field_name not in arguments or arguments[field_name] is None:
                continue
            raw_val = arguments[field_name]
            if isinstance(raw_val, str):
                stripped = raw_val.strip()
                if not stripped:
                    if field_name == "to":
                        return "Gmail field 'to' must contain at least one valid email address."
                    continue
                for recipient in stripped.split(","):
                    if not _validate_single_email_recipient(recipient):
                        return (
                            f"Invalid email address in Gmail field '{field_name}': "
                            f"{recipient.strip()!r}."
                        )
            elif isinstance(raw_val, list):
                if field_name == "to" and not raw_val:
                    return "Gmail field 'to' must contain at least one valid email address."
                for entry in raw_val:
                    if not isinstance(entry, str) or not _validate_single_email_recipient(entry):
                        return f"Invalid email address in Gmail field '{field_name}': {entry!r}."
            else:
                return f"Gmail field '{field_name}' must be a string or list of email addresses."

    for field_path, text_val in _iter_string_fields(arguments):
        issue = _find_token_collapse_issue(text_val)
        if issue is not None:
            return f"Corrupted argument '{field_path}': {issue}."

    return None


def _validate_tool_arguments(
    tool_schema: Mapping[str, Any],
    arguments: Mapping[str, Any],
) -> str | None:
    """Validate required fields and primitive types against an OpenAI tool schema."""
    fn = tool_schema.get("function")
    params = fn.get("parameters") if isinstance(fn, Mapping) else tool_schema
    if not isinstance(params, Mapping):
        return None
    raw_required = params.get("required")
    required = [str(k) for k in raw_required] if isinstance(raw_required, Sequence) else []
    properties = params.get("properties")
    prop_map = properties if isinstance(properties, Mapping) else {}

    missing = [key for key in required if key not in arguments or arguments[key] is None]
    if missing:
        return f"Missing required argument(s): {', '.join(missing)}."

    for key, val in arguments.items():
        if val is None:
            continue
        prop = prop_map.get(key)
        if not isinstance(prop, Mapping):
            continue
        expected = prop.get("type")
        if not isinstance(expected, str):
            continue
        if expected == "string" and not isinstance(val, str):
            return f"Invalid type for {key!r}: expected string."
        if expected == "integer" and (not isinstance(val, int) or isinstance(val, bool)):
            return f"Invalid type for {key!r}: expected integer."
        if expected == "number" and (not isinstance(val, (int, float)) or isinstance(val, bool)):
            return f"Invalid type for {key!r}: expected number."
        if expected == "boolean" and not isinstance(val, bool):
            return f"Invalid type for {key!r}: expected boolean."
        if expected == "array" and not isinstance(val, list):
            return f"Invalid type for {key!r}: expected array."
        if expected == "object" and not isinstance(val, Mapping):
            return f"Invalid type for {key!r}: expected object."
    return None


MAX_XML_TOOL_RECOVERY_RETRIES = 3

_TOOL_CALL_BLOCK_RE = re.compile(
    r"<tool_call>\s*([\s\S]*?)\s*</tool_call>",
    re.IGNORECASE,
)
_XML_FUNCTION_BLOCK_RE = re.compile(
    r"<function\s*(?:=|\s+name\s*=)\s*[\"']?([^\"'>\s]+)[\"']?\s*>([\s\S]*?)</function>",
    re.IGNORECASE,
)
_XML_PARAM_EQ_RE = re.compile(
    r"<parameter\s*=\s*[\"']?([^\"'>\s]+)[\"']?\s*>([\s\S]*?)</parameter>",
    re.IGNORECASE,
)
_XML_PARAM_DRIFTED_RE = re.compile(
    r"<parameter>\s*([^<]+?)\s*</parameter>\s*<value>([\s\S]*?)</value>",
    re.IGNORECASE,
)


def _strip_tool_call_blocks(text: str) -> str:
    if not text:
        return ""
    cleaned = _TOOL_CALL_BLOCK_RE.sub("", text).strip()
    return re.sub(r"\n{3,}", "\n\n", cleaned)


def _normalize_recovered_tool_name(
    raw_name: str,
    catalog_by_canonical: Mapping[str, Mapping[str, Any]],
    active_namespaces: set[str] | frozenset[str],
) -> str:
    cleaned = raw_name.strip().strip("\"'")
    if not cleaned:
        return ""
    if cleaned in catalog_by_canonical:
        try:
            return canonical_to_wire_name(cleaned)
        except ValueError:
            return cleaned
    try:
        canonical = wire_to_canonical_name(cleaned)
        if canonical in catalog_by_canonical:
            return cleaned
    except ValueError:
        pass
    if "__" not in cleaned and "." not in cleaned:
        all_matches = [canon for canon in catalog_by_canonical if canon.split(".", 1)[1] == cleaned]
        active_matches = [
            canon for canon in all_matches if canon.split(".", 1)[0] in active_namespaces
        ]
        chosen = (
            active_matches
            if len(active_matches) == 1
            else (all_matches if len(all_matches) == 1 else [])
        )
        if len(chosen) == 1:
            try:
                return canonical_to_wire_name(chosen[0])
            except ValueError:
                return chosen[0]
    return cleaned


def _coerce_xml_param_value(raw_value: str, prop_schema: Any) -> Any:
    val_str = raw_value.strip()
    expected = prop_schema.get("type") if isinstance(prop_schema, Mapping) else None
    if expected == "string":
        return val_str
    if expected == "boolean":
        low = val_str.lower()
        if low == "true":
            return True
        if low == "false":
            return False
        return val_str
    if expected == "integer":
        try:
            return int(val_str)
        except ValueError:
            return val_str
    if expected == "number":
        try:
            return float(val_str)
        except ValueError:
            return val_str
    if expected in ("array", "object"):
        try:
            return json.loads(val_str)
        except ValueError:
            return val_str
    low = val_str.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    if (val_str.startswith("{") and val_str.endswith("}")) or (
        val_str.startswith("[") and val_str.endswith("]")
    ):
        try:
            return json.loads(val_str)
        except ValueError:
            return val_str
    return val_str


def extract_xml_tool_calls(
    content: str,
    *,
    catalog_by_canonical: Mapping[str, Mapping[str, Any]],
    active_namespaces: set[str] | frozenset[str],
    step: int = 0,
) -> tuple[list[LLMToolCall], str]:
    """Extract tool calls from <tool_call> XML/JSON blocks and strip them from visible text."""
    if not content or "<tool_call" not in content.lower():
        return [], content

    visible = _strip_tool_call_blocks(content)
    extracted: list[LLMToolCall] = []

    def _schema_props_for(wire_name: str) -> Mapping[str, Any]:
        try:
            canon = wire_to_canonical_name(wire_name)
        except ValueError:
            canon = wire_name
        schema = catalog_by_canonical.get(canon) or {}
        fn = schema.get("function") if isinstance(schema, Mapping) else None
        params = fn.get("parameters") if isinstance(fn, Mapping) else None
        props = params.get("properties") if isinstance(params, Mapping) else None
        return props if isinstance(props, Mapping) else {}

    for block_match in _TOOL_CALL_BLOCK_RE.finditer(content):
        inner = block_match.group(1).strip()
        if not inner:
            continue

        fn_matches = list(_XML_FUNCTION_BLOCK_RE.finditer(inner))
        if fn_matches:
            for fn_m in fn_matches:
                wire_name = _normalize_recovered_tool_name(
                    fn_m.group(1),
                    catalog_by_canonical,
                    active_namespaces,
                )
                if not wire_name:
                    continue
                body = fn_m.group(2)
                props = _schema_props_for(wire_name)
                args: dict[str, Any] = {}
                for pm in _XML_PARAM_EQ_RE.finditer(body):
                    pname = pm.group(1).strip().strip("\"'")
                    if pname:
                        args[pname] = _coerce_xml_param_value(pm.group(2), props.get(pname))
                for dm in _XML_PARAM_DRIFTED_RE.finditer(body):
                    pname = dm.group(1).strip().strip("\"'")
                    if pname and pname not in args:
                        args[pname] = _coerce_xml_param_value(dm.group(2), props.get(pname))
                call_id = f"xml_call_{step}_{len(extracted)}"
                extracted.append(
                    LLMToolCall(
                        id=call_id,
                        name=wire_name,
                        arguments_raw=json.dumps(args, separators=(",", ":")),
                    )
                )
            continue

        # JSON Hermes format: {"name": "...", "arguments": {...}}
        try:
            decoded = json.loads(inner)
        except ValueError:
            continue
        items = decoded if isinstance(decoded, list) else [decoded]
        for obj in items:
            if not isinstance(obj, Mapping):
                continue
            raw_name = obj.get("name")
            if not isinstance(raw_name, str) or not raw_name.strip():
                continue
            wire_name = _normalize_recovered_tool_name(
                raw_name,
                catalog_by_canonical,
                active_namespaces,
            )
            if not wire_name:
                continue
            raw_args = obj.get("arguments") if "arguments" in obj else obj.get("parameters", {})
            if isinstance(raw_args, str):
                try:
                    parsed_args = json.loads(raw_args) if raw_args.strip() else {}
                except ValueError:
                    parsed_args = {}
                args_dict = dict(parsed_args) if isinstance(parsed_args, Mapping) else {}
            elif isinstance(raw_args, Mapping):
                args_dict = dict(raw_args)
            else:
                args_dict = {}
            call_id = f"xml_call_{step}_{len(extracted)}"
            extracted.append(
                LLMToolCall(
                    id=call_id,
                    name=wire_name,
                    arguments_raw=json.dumps(args_dict, separators=(",", ":")),
                )
            )

    return extracted, visible


def _serialize_openai_tool_calls(tool_calls: tuple[LLMToolCall, ...]) -> list[dict[str, Any]]:
    return [
        {
            "id": tc.id,
            "type": "function",
            "function": {
                "name": tc.name,
                "arguments": sanitize_tool_arguments_json(tc.arguments_raw),
            },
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
        memory_manager: MemoryManager | None = None,
        skill_registry: SkillRegistry | None = None,
        prompt_registry: PromptRegistry | None = None,
        data_vault: DataVault | None = None,
        connector_registry: ConnectorRegistry | None = None,
        custom_mcp_registry: CustomMcpRegistry | None = None,
        cloud_router: CloudRouter | None = None,
        browser_service: BrowserService | None = None,
        coding_policy_store: CodingPolicyStore | None = None,
        coding_staging: CodingStagingManager | None = None,
        coding_checkpoints: CheckpointStore | None = None,
        coding_history_store: CodingCommandHistoryStore | None = None,
        orchestrator_policy_store: OrchestratorPolicyStore | None = None,
        global_event_callback: EventCallback | None = None,
        session_updated_callback: Callable[[str], Awaitable[None]] | None = None,
        enable_auto_summarize: bool = True,
        max_steps: int = 8,
    ) -> None:
        self.config = config
        self.db = db
        self.policy = policy
        self.llm_client = llm_client
        self.mcp_hub = mcp_hub
        runtime_dir = config.db_path.parent.resolve(strict=False)
        from assistant_agent.coding.checkpoints import CheckpointStore as _CheckpointStore
        from assistant_agent.coding.history import CodingCommandHistoryStore as _HistoryStore
        from assistant_agent.coding.orchestrator_policy import (
            OrchestratorPolicyStore as _OrchPolicyStore,
        )
        from assistant_agent.coding.policy_store import CodingPolicyStore as _CodingPolicyStore
        from assistant_agent.coding.staging import CodingStagingManager as _CodingStaging

        self.coding_policy_store = (
            coding_policy_store
            if coding_policy_store is not None
            else _CodingPolicyStore(
                repo_root=policy._repo_root,
                runtime_dir=runtime_dir,
                home_dir=policy._home_dir,
            )
        )
        self.coding_staging = (
            coding_staging
            if coding_staging is not None
            else _CodingStaging(self.coding_policy_store.staging_dir, db=db)
        )
        self.coding_checkpoints = (
            coding_checkpoints
            if coding_checkpoints is not None
            else _CheckpointStore(self.coding_policy_store.checkpoints_dir)
        )
        self.coding_history_store = (
            coding_history_store if coding_history_store is not None else _HistoryStore(db)
        )
        self.orchestrator_policy_store = (
            orchestrator_policy_store
            if orchestrator_policy_store is not None
            else _OrchPolicyStore(runtime_dir=runtime_dir)
        )
        self.global_event_callback = global_event_callback
        self.session_updated_callback = session_updated_callback
        self.prompt_registry = (
            prompt_registry
            if prompt_registry is not None
            else PromptRegistry(
                resolve_default_prompts_dir(config.prompts_dir, repo_root=policy._repo_root),
                repo_root=policy._repo_root,
            )
        )
        self._read_files_by_session: dict[str, set[str]] = {}
        self.vision_inspector = (
            vision_inspector
            if vision_inspector is not None
            else VisionInspector(
                llm_client=llm_client,
                config=config,
                repo_root=policy._repo_root,
                home_dir=policy._home_dir,
                prompt_registry=self.prompt_registry,
                db=db,
            )
        )
        self.memory_manager = (
            memory_manager
            if memory_manager is not None
            else MemoryManager(
                db=db,
                llm_client=llm_client,
                config=config,
                prompt_registry=self.prompt_registry,
            )
        )
        self.skill_registry = (
            skill_registry
            if skill_registry is not None
            else SkillRegistry(config.skills_dir, repo_root=policy._repo_root)
        )
        self.data_vault = (
            data_vault
            if data_vault is not None
            else DataVault(
                db=db,
                llm_client=llm_client,
                data_dir=config.data_dir,
                repo_root=policy._repo_root,
            )
        )
        if browser_service is not None:
            self.browser_service = browser_service
        else:
            runtime_dir = config.db_path.parent.resolve(strict=False)
            policy_path = (runtime_dir / "browser_policy.json").resolve(strict=False)
            default_prof = (
                config.get_profile(config.default_profile)
                if config.default_profile in config.model_profiles
                else None
            )
            self.browser_service = BrowserService(
                policy_store=BrowserPolicyStore(policy_path),
                db=db,
                llm_client=llm_client,
                vision_inspector=self.vision_inspector,
                repo_root=policy._repo_root,
                runtime_dir=runtime_dir,
                default_profile=default_prof,
                prompt_registry=self.prompt_registry,
            )
        self.connector_registry = (
            connector_registry
            if connector_registry is not None
            else ConnectorRegistry(
                db=db,
                policy=policy,
                mcp_hub=mcp_hub,
                vision_inspector=self.vision_inspector,
                browser_service=self.browser_service,
                data_dir=config.data_dir,
                runtime_dir=config.db_path.parent,
                repo_root=policy._repo_root,
                extra_secrets_provider=self.memory_manager._extra_secrets,
            )
        )
        self.custom_mcp_registry = (
            custom_mcp_registry
            if custom_mcp_registry is not None
            else CustomMcpRegistry(config.custom_mcps_path, repo_root=policy._repo_root)
        )
        if cloud_router is not None:
            self.cloud_router = cloud_router
        else:
            default_cloud_vault = (
                config.db_path.parent / "credentials" / "cloud_providers.json"
            ).resolve(strict=False)
            self.cloud_router = CloudRouter(
                registry=CloudProviderRegistry(default_cloud_vault),
                db=db,
                extra_secrets_provider=self.memory_manager._extra_secrets,
                prompt_registry=self.prompt_registry,
            )
        self.enable_auto_summarize = enable_auto_summarize
        self._summarizing_sessions: set[str] = set()
        self._background_tasks: set[asyncio.Task[None]] = set()
        self.max_steps = max_steps
        from .subagents import SubagentExecutor

        self.subagent_executor = SubagentExecutor(self)

    def _google_credentials_dir(self) -> Path:
        raw = Path(self.config.google_credentials_dir)
        if raw.is_absolute():
            return raw.resolve(strict=False)
        return (self.policy._repo_root / raw).resolve(strict=False)

    def _github_credentials_dir(self) -> Path:
        raw = Path(self.config.github_credentials_dir)
        if raw.is_absolute():
            return raw.resolve(strict=False)
        return (self.policy._repo_root / raw).resolve(strict=False)

    def _precheck_google_write_account(
        self,
        canonical_name: str,
        args: dict[str, Any],
    ) -> tuple[dict[str, Any], str | None, str | None]:
        """Pre-validate multi-account Google write/draft/send before approval creation/execution.

        Returns (bound_args, resolved_display_label, denial_reason).
        """
        svc = _google_service_for_tool(canonical_name)
        if svc is None:
            return args, None, None
        creds_dir = self._google_credentials_dir()
        repo_root_str = str(self.policy._repo_root)
        if repo_root_str not in sys.path:
            sys.path.insert(0, repo_root_str)
        from mcp_servers.google_workspace.accounts import (
            GoogleAccountError,
            accounts_registry_path,
            resolve_account,
        )

        if not accounts_registry_path(creds_dir).is_file():
            return args, None, None

        try:
            acct = resolve_account(
                creds_dir,
                account_selector=str(args.get("account") or ""),
                service=svc,
                is_write=True,
            )
        except GoogleAccountError as exc:
            return args, None, str(exc)

        resolved_label = acct.display_label()
        bound_args = {**args, "account": resolved_label}
        return bound_args, resolved_label, None

    def _precheck_github_write_account(
        self,
        canonical_name: str,
        args: dict[str, Any],
    ) -> tuple[dict[str, Any], str | None, str | None]:
        """Pre-validate multi-account GitHub external write before approval creation/execution.

        Returns (bound_args, resolved_display_label, denial_reason).
        """
        if canonical_name not in _GITHUB_WRITE_TOOLS:
            return args, None, None
        creds_dir = self._github_credentials_dir()
        repo_root_str = str(self.policy._repo_root)
        if repo_root_str not in sys.path:
            sys.path.insert(0, repo_root_str)
        from mcp_servers.github_mcp.accounts import (
            GitHubAccountError,
            accounts_registry_path,
            resolve_account,
        )

        if not accounts_registry_path(creds_dir).is_file():
            return args, None, None

        try:
            acct = resolve_account(
                creds_dir,
                account_selector=str(args.get("account") or ""),
                is_write=True,
            )
        except GitHubAccountError as exc:
            return args, None, str(exc)

        resolved_label = acct.display_label()
        bound_args = {**args, "account": resolved_label}
        return bound_args, resolved_label, None

    def _precheck_external_write_account(
        self,
        canonical_name: str,
        args: dict[str, Any],
    ) -> tuple[dict[str, Any], str | None, str | None, str | None]:
        """Dispatch multi-account write pre-checks for Google Workspace and GitHub."""
        if canonical_name.startswith("google."):
            bound, label, err = self._precheck_google_write_account(canonical_name, args)
            return bound, label, err, "Google"
        if canonical_name in _GITHUB_WRITE_TOOLS:
            bound, label, err = self._precheck_github_write_account(canonical_name, args)
            return bound, label, err, "GitHub"
        return args, None, None, None

    def _evaluate_policy(self, canonical_name: str, args: dict[str, Any]) -> PolicyEvaluation:
        if not getattr(self.policy, "_has_custom_external_send_provider", False):
            sec = self.db.get_external_send_security()
            return self.policy.evaluate(
                canonical_name,
                args,
                external_send_enabled=sec.external_send_enabled,
                send_pin_configured=sec.pin_configured,
            )
        return self.policy.evaluate(canonical_name, args)

    def _get_session(self, session_id: str) -> Any:
        session = self.db.get_session(session_id)
        if session is None:
            raise KeyError(f"Session not found: {session_id!r}")
        return session

    def resolve_model_profile(
        self,
        profile_name: str | None = None,
        reasoning_effort: ThinkingLevel | None = None,
        *,
        user_default_reasoning_effort: str | None = None,
    ) -> tuple[ModelProfile, str | None]:
        """Resolve a local or cloud:* model profile and effective thinking level."""
        key = self.config.default_profile if profile_name is None else profile_name
        if is_cloud_model_id(key):
            from assistant_agent.cloud.adapters import resolve_cloud_thinking_config

            cloud_model = self.cloud_router.registry.get_model(key)
            provider = self.cloud_router.registry.get_provider(cloud_model.provider_id)
            if cloud_model.deprecated:
                raise ValueError(
                    f"Cloud model {key!r} is deprecated (upstream 404): "
                    f"{cloud_model.last_error or 'model not found upstream'}."
                )
            if not provider.enabled:
                raise ValueError(f"Cloud provider {provider.name!r} is disabled.")
            if not cloud_model.enabled:
                raise ValueError(f"Cloud model {key!r} is disabled.")
            if not cloud_model.allow_in_chat:
                raise ValueError(f"Cloud model {key!r} is not allowed for direct chat.")
            thinking_cfg = resolve_cloud_thinking_config(provider, cloud_model)
            cloud_target = resolve_prompt_target(
                cloud_model.id,
                self.config.model_profiles,
                provider,
                cloud_model_record=cloud_model,
            )
            profile = ModelProfile(
                model=cloud_model.id,
                display_name=cloud_model.display_name,
                short_label=cloud_model.display_name,
                context_window=cloud_model.context_window,
                supports_vision=cloud_model.supports_vision,
                supports_tools=cloud_model.supports_tools,
                supports_parallel_tool_calls=True,
                prompt_tier=cloud_target.tier,
                prompt_family=cloud_target.family,
                resource_pool=f"cloud:{cloud_model.provider_id}",
                thinking_mode=thinking_cfg["thinking_mode"],
                thinking_options=tuple(thinking_cfg["thinking_options"]),
                default_thinking=thinking_cfg["default_thinking"],
                supports_reasoning_effort=thinking_cfg["supports_reasoning_effort"],
                reasoning_efforts=tuple(thinking_cfg["reasoning_efforts"]),
                default_reasoning_effort=thinking_cfg["default_reasoning_effort"],
            )
            valid_opts = set(thinking_cfg["thinking_options"])
            supported_opts = set(thinking_cfg.get("supported_reasoning_efforts") or valid_opts)
            if reasoning_effort == "xhigh" and "xhigh" in supported_opts:
                resolved_cloud_effort: str | None = "xhigh"
            elif reasoning_effort == "xhigh" and "high" in valid_opts:
                resolved_cloud_effort = "high"
            elif reasoning_effort is not None and reasoning_effort in valid_opts:
                resolved_cloud_effort = reasoning_effort
            elif user_default_reasoning_effort == "xhigh" and "xhigh" in supported_opts:
                resolved_cloud_effort = "xhigh"
            elif user_default_reasoning_effort == "xhigh" and "high" in valid_opts:
                resolved_cloud_effort = "high"
            elif (
                user_default_reasoning_effort is not None
                and user_default_reasoning_effort in valid_opts
            ):
                resolved_cloud_effort = user_default_reasoning_effort
            else:
                resolved_cloud_effort = thinking_cfg["default_thinking"]
            return (profile, resolved_cloud_effort)
        return self.config.resolve_profile_and_effort(
            key,
            reasoning_effort,
            user_default_reasoning_effort=user_default_reasoning_effort,
        )

    def _resolve_prompt_target_for_model(
        self,
        profile: ModelProfile | None = None,
        model_id: str | None = None,
    ) -> PromptTarget:
        eff_model_id = model_id or (
            profile.model if profile is not None else self.config.default_profile
        )
        cloud_provider = None
        cloud_model = None
        if eff_model_id and is_cloud_model_id(eff_model_id):
            try:
                cloud_model = self.cloud_router.registry.get_model(eff_model_id)
                cloud_provider = self.cloud_router.registry.get_provider(cloud_model.provider_id)
            except KeyError:
                cloud_model = None
                cloud_provider = None
        return resolve_prompt_target(
            eff_model_id,
            self.config.model_profiles,
            cloud_provider,
            model_profile=profile,
            cloud_model_record=cloud_model,
        )

    def compose_static_core_prompt(
        self,
        *,
        profile: ModelProfile | None = None,
        model_id: str | None = None,
    ) -> str:
        """Render the strictly KV-cache-invariant static core prefix for a model target."""
        eff_profile = profile
        if eff_profile is None and model_id is None:
            eff_profile = self.config.get_profile(self.config.default_profile)
        target = self._resolve_prompt_target_for_model(eff_profile, model_id=model_id)
        overrides = self.db.get_prompt_overrides()
        return compose_static_core_from_registry(
            registry=self.prompt_registry,
            overrides=overrides,
            target=target,
        )

    def _resolve_session_workspace_context(
        self,
        session_id: str | None,
        *,
        workspace_trusted_override: bool | None = None,
    ) -> MergedSkillsView:
        cfg_policy = self.coding_policy_store.get()
        eff_ws: str | None = None
        workspace_trusted = True
        if session_id is not None:
            sess = self.db.get_session(session_id)
            if sess is not None:
                raw_ws = getattr(sess, "workspace_path", None)
                if isinstance(raw_ws, str) and raw_ws.strip():
                    eff_ws = raw_ws.strip()
                workspace_trusted = bool(getattr(sess, "workspace_trusted", True))
        if workspace_trusted_override is not None:
            workspace_trusted = bool(workspace_trusted_override)
        return self.skill_registry.resolve_for_workspace(
            eff_ws,
            workspace_trusted=workspace_trusted,
            protected_dirs=cfg_policy.protected_directories,
            home_dir=self.policy._home_dir,
            repo_root=self.policy._repo_root,
        )

    def _format_skills_index_body(
        self,
        merged_view: MergedSkillsView | None = None,
    ) -> str:
        if merged_view is not None:
            summaries = merged_view.build_skills_index()
        else:
            summaries = [
                s for s in self.skill_registry.list_skills(include_disabled=False) if s.description
            ]
        if not summaries:
            return ""
        lines = [
            "Optional reference guides (not executable tools; "
            "call `skills__load` with a slug to read):"
        ]
        for s in sorted(summaries, key=lambda item: item.slug):
            tag = " [workspace]" if s.source == "workspace" else ""
            lines.append(f"- /{s.slug}{tag}: {s.description}")
        return "\n".join(lines)

    def _compose_system_prompt(
        self,
        *,
        session_id: str | None = None,
        profile: ModelProfile | None = None,
        model_id: str | None = None,
        mode: str = "solo",
        priority_connectors_block: str = "",
        tool_catalog_block: str = "",
        jit_micro_rules_block: str = "",
        active_namespaces: Iterable[str] = (),
        coding_mode_override: str | None = None,
        workspace_trusted_override: bool | None = None,
    ) -> str:
        del jit_micro_rules_block
        eff_profile = profile
        if eff_profile is None and model_id is None:
            eff_profile = self.config.get_profile(self.config.default_profile)
        target = self._resolve_prompt_target_for_model(eff_profile, model_id=model_id)
        overrides = self.db.get_prompt_overrides()
        user_profile = self.db.get_user_profile()
        display_name = str(user_profile.get("display_name") or "")
        core_block = ""
        if user_profile.get("memory_enabled", True):
            try:
                core_block = self.memory_manager.format_core_memories_block()
            except Exception as exc:  # pragma: no cover - defensive fallback
                logger.warning("Failed to load core memories: %s", exc)
        skills_body = ""
        workspace_instructions_body = ""
        try:
            merged_view = self._resolve_session_workspace_context(
                session_id,
                workspace_trusted_override=workspace_trusted_override,
            )
            skills_body = self._format_skills_index_body(merged_view)
            workspace_instructions_body = render_agents_md_block(
                merged_view.agents_md,
                tier=target.tier,
            )
        except Exception as exc:  # pragma: no cover - defensive fallback
            logger.warning("Failed to load workspace context / skills index: %s", exc)
        coding_mode = coding_mode_override or self.get_effective_coding_mode(session_id)
        permission_mode = self.get_effective_permission_mode(session_id)
        eff_ws = self.get_effective_workspace(session_id)
        sandbox_net = bool(self.coding_policy_store.get().sandbox_network_enabled)
        runtime_ctx = format_runtime_context_block(
            workspace_path=str(eff_ws) if eff_ws is not None else None,
            coding_mode=coding_mode,
            permission_mode=permission_mode,
            sandbox_network_enabled=sandbox_net,
        )
        _, _, full_prompt = compose_system_prompt_from_registry(
            registry=self.prompt_registry,
            overrides=overrides,
            target=target,
            user_display_name=display_name,
            core_memories_body=core_block,
            skills_index_body=skills_body,
            coding_mode=coding_mode,
            runtime_context_body=runtime_ctx,
            workspace_instructions_body=workspace_instructions_body,
            mode=mode,
            priority_connectors_body=priority_connectors_block,
            tool_catalog_body=tool_catalog_block,
            active_namespaces=active_namespaces,
        )
        return full_prompt

    def _build_active_skills_context(
        self,
        session: Any,
        active_skills: list[str] | None = None,
        *,
        merged_view: MergedSkillsView | None = None,
    ) -> str:
        """Load pinned + per-turn requested skill bodies for injection before latest user turn."""
        ordered_slugs: list[str] = []
        seen: set[str] = set()
        raw_pinned = getattr(session, "pinned_skills_json", None)
        if isinstance(raw_pinned, str) and raw_pinned.strip():
            try:
                parsed = json.loads(raw_pinned)
                if isinstance(parsed, list):
                    for item in parsed:
                        if isinstance(item, str) and item.strip() and item.strip() not in seen:
                            seen.add(item.strip())
                            ordered_slugs.append(item.strip())
            except ValueError:
                pass
        for item in active_skills or []:
            if isinstance(item, str) and item.strip() and item.strip() not in seen:
                seen.add(item.strip())
                ordered_slugs.append(item.strip())

        if not ordered_slugs:
            return ""

        loader = merged_view if merged_view is not None else self.skill_registry
        blocks: list[str] = []
        for slug in ordered_slugs[:16]:
            try:
                detail = loader.load_skill(slug)
            except (SkillValidationError, SkillNotFoundError, SkillDisabledError) as exc:
                logger.warning("Skipping active skill %r: %s", slug, exc)
                continue
            src_tag = " [workspace]" if detail.summary.source == "workspace" else ""
            header = f"[Active Skill: /{detail.summary.slug}{src_tag}]"
            res_list = detail.summary.resources or detail.summary.references
            if res_list:
                refs_line = ", ".join(res_list)
                blocks.append(
                    f"{header}\nDescription: {detail.summary.description}\n"
                    f"Resources: {refs_line}\n\n{detail.body}"
                )
            else:
                blocks.append(
                    f"{header}\nDescription: {detail.summary.description}\n\n{detail.body}"
                )
        return "\n\n".join(blocks)

    def _build_workspace_context(
        self,
        session_id: str,
        *,
        supports_vision: bool,
    ) -> str:
        """Build bounded per-session workspace context (attached files, images, GitHub repos)."""
        attachments = self.db.list_session_attachments(session_id)
        repos = self.db.list_session_repos(session_id)
        if not attachments and not repos:
            return ""

        sections: list[str] = ["[Session Workspace Context]"]
        doc_budget_remaining = 16_000
        doc_lines: list[str] = []
        image_lines: list[str] = []

        for att in attachments:
            if att.is_image:
                if supports_vision:
                    image_lines.append(
                        f"- {att.filename} ({att.file_type}, path: {att.abs_path}) — "
                        "attached workspace image (inspectable directly or via "
                        "vision__inspect_image)."
                    )
                else:
                    image_lines.append(
                        f"- {att.filename} ({att.file_type}, path: {att.abs_path}) — "
                        f'Call vision__inspect_image(path="{att.abs_path}") to inspect this image.'
                    )
                continue

            header = f"### {att.filename} ({att.file_type}, path: {att.abs_path})"
            if att.parse_error:
                doc_lines.append(f"{header}\nParse error: {att.parse_error}")
                continue
            text = (att.extracted_text or "").strip()
            if not text:
                doc_lines.append(f"{header}\n(No extractable text)")
                continue
            if doc_budget_remaining <= 0:
                doc_lines.append(
                    f"{header}\n_(Total workspace document context budget reached; "
                    f"read slices via files_rag at {att.abs_path})_"
                )
                continue
            slice_limit = min(6_000, doc_budget_remaining)
            snippet = text[:slice_limit]
            doc_budget_remaining -= len(snippet)
            if len(text) > slice_limit:
                snippet += (
                    f"\n_(Truncated {len(text) - slice_limit} chars; "
                    f"read further slices via files_rag at {att.abs_path})_"
                )
            doc_lines.append(f"{header}\n{snippet}")

        if doc_lines:
            sections.append("Attached Documents:\n" + "\n\n".join(doc_lines))
        if image_lines:
            sections.append("Attached Workspace Images:\n" + "\n".join(image_lines))

        if repos:
            repo_blocks: list[str] = []
            for repo in repos:
                clone_mode = "full" if repo.is_full_clone else "shallow"
                branch_note = f", branch={repo.branch}" if repo.branch else ""
                trunc_note = " (tree truncated)" if repo.tree_truncated else ""
                tree_body = repo.tree_text.strip() or "(empty repository)"
                repo_blocks.append(
                    f"### {repo.owner}/{repo.repo} ({clone_mode}{branch_note}, "
                    f"{repo.file_count} files / {repo.dir_count} dirs, "
                    f"local_path: {repo.local_path}){trunc_note}\n"
                    f"```text\n{tree_body}\n```"
                )
            sections.append(
                "Attached GitHub Repositories "
                "(inspect/search files using files_rag or dev_ops under PolicyEngine):\n"
                + "\n\n".join(repo_blocks)
            )

        return "\n\n".join(sections)

    def _build_openai_messages(
        self,
        session_id: str,
        *,
        profile: ModelProfile | None = None,
        mode: str = "solo",
        turn_memory_context: str = "",
        turn_skills_context: str = "",
        turn_workspace_context: str = "",
        turn_connectors_context: str = "",
        priority_connectors_block: str = "",
        tool_catalog_block: str = "",
        jit_micro_rules_block: str = "",
        active_namespaces: Iterable[str] = (),
        workspace_trusted_override: bool | None = None,
    ) -> list[dict[str, Any]]:
        system_prompt = self._compose_system_prompt(
            session_id=session_id,
            profile=profile,
            mode=mode,
            priority_connectors_block=priority_connectors_block,
            tool_catalog_block=tool_catalog_block,
            jit_micro_rules_block=jit_micro_rules_block,
            active_namespaces=active_namespaces,
            workspace_trusted_override=workspace_trusted_override,
        )
        messages: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}]

        latest_compaction = self.db.get_latest_compaction(session_id)
        if latest_compaction is not None:
            messages.append(
                {
                    "role": "assistant",
                    "content": (
                        f"[Earlier Conversation Summary — compacted through "
                        f"{latest_compaction.compacted_through_message_id}]\n"
                        f"{latest_compaction.summary_text}"
                    ),
                }
            )

        db_msgs = slice_messages_after_compaction(
            self.db.get_messages(session_id),
            latest_compaction,
        )
        last_user_idx = -1
        for idx, msg in enumerate(db_msgs):
            if msg.role == "user":
                last_user_idx = idx

        prefix_parts = [
            p
            for p in (
                turn_memory_context,
                turn_skills_context,
                turn_workspace_context,
                turn_connectors_context,
            )
            if p
        ]
        # Preserve workspace/AGENTS.md/skills context if mid-turn compaction folded the user prompt.
        if last_user_idx == -1 and prefix_parts:
            messages.append({"role": "system", "content": "\n\n".join(prefix_parts)})

        history_entries: list[dict[str, Any]] = []
        for idx, msg in enumerate(db_msgs):
            if msg.role == "assistant":
                entry: dict[str, Any] = {"role": "assistant", "content": msg.content}
                if msg.tool_calls_json:
                    loaded_tcs = json.loads(msg.tool_calls_json)
                    if isinstance(loaded_tcs, list):
                        sanitized_tcs: list[Any] = []
                        for tc in loaded_tcs:
                            if isinstance(tc, Mapping):
                                tc_copy = dict(tc)
                                fn = tc_copy.get("function")
                                if isinstance(fn, Mapping):
                                    fn_copy = dict(fn)
                                    fn_copy["arguments"] = sanitize_tool_arguments_json(
                                        fn_copy.get("arguments")
                                    )
                                    tc_copy["function"] = fn_copy
                                sanitized_tcs.append(tc_copy)
                            else:
                                sanitized_tcs.append(tc)
                        entry["tool_calls"] = sanitized_tcs
                    else:
                        entry["tool_calls"] = loaded_tcs
                    has_later_final = any(
                        later.role == "assistant" and not later.tool_calls_json
                        for later in db_msgs[idx + 1 :]
                    )
                    if (
                        idx > last_user_idx
                        and not has_later_final
                        and isinstance(msg.reasoning_content, str)
                        and msg.reasoning_content.strip()
                    ):
                        entry["reasoning_content"] = msg.reasoning_content
                history_entries.append(entry)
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
                history_entries.append(entry)
            else:
                content = msg.content
                if idx == last_user_idx and prefix_parts:
                    content = "\n\n".join([*prefix_parts, content])
                history_entries.append({"role": msg.role, "content": content})

        pruned_history, _ = prune_bulky_tool_outputs(
            history_entries,
            protected_tail_count=4,
            max_tool_chars=600,
        )
        messages.extend(pruned_history)
        return messages

    def get_session_context(
        self,
        session_id: str,
        *,
        model_profile: str | None = None,
        reasoning_effort: str | None = None,
    ) -> tuple[ContextUsage, list[CompactionRecord]]:
        """Compute live context usage and return chronological compaction records for a session."""
        session = self._get_session(session_id)
        profile_name = model_profile or session.model_profile
        user_profile = self.db.get_user_profile()
        try:
            profile, resolved_effort = self.resolve_model_profile(
                profile_name,
                reasoning_effort,  # type: ignore[arg-type]
                user_default_reasoning_effort=user_profile.get("default_reasoning_effort"),
            )
        except (KeyError, ValueError):
            # Read-only session inspection must still load when a saved model was disabled/removed.
            # This never changes execution routing (run_turn still calls resolve_model_profile).
            profile = ModelProfile(
                model=profile_name,
                display_name=profile_name,
                short_label=profile_name,
                context_window=max(
                    1024, int(getattr(session, "last_context_window", 32768) or 32768)
                ),
            )
            resolved_effort = None
        all_msgs = self.db.get_messages(session_id)
        compactions = self.db.list_compactions(session_id)
        sys_chars = len(self._compose_system_prompt())
        usage = compute_context_usage(
            session,
            all_msgs,
            compactions,
            profile,
            reasoning_effort=resolved_effort,
            system_prompt_chars=sys_chars,
        )
        return usage, compactions

    async def compact_session_now(
        self,
        session_id: str,
        *,
        focus: str | None = None,
        keep_recent_turns: int = 4,
        keep_recent_messages: int = 6,
        allow_mid_turn: bool = False,
        mid_turn: bool = False,
        preserve_read_files: bool = True,
        trigger: Literal["manual", "auto"] = "manual",
        model_profile: str | None = None,
        reasoning_effort: str | None = None,
        on_event: EventCallback | None = None,
    ) -> CompactionOutcome:
        """Run lossless 2-stage compaction on the active model, audit it, and emit WS event."""
        session = self._get_session(session_id)
        profile_name = model_profile or session.model_profile
        user_profile = self.db.get_user_profile()
        profile, resolved_effort = self.resolve_model_profile(
            profile_name,
            reasoning_effort,  # type: ignore[arg-type]
            user_default_reasoning_effort=user_profile.get("default_reasoning_effort"),
        )
        extra_secrets = self.memory_manager._extra_secrets()
        sys_chars = len(self._compose_system_prompt())
        t0 = time.monotonic()
        compaction_llm: Any = self.llm_client
        if is_cloud_model_id(profile.model):

            class _CloudCompactionClient:
                def __init__(self, router: CloudRouter, sid: str) -> None:
                    self._router = router
                    self._sid = sid

                async def chat_completion(
                    self,
                    c_profile: ModelProfile,
                    c_messages: list[dict[str, Any]],
                    *,
                    tools: list[dict[str, Any]] | None = None,
                    max_tokens: int | None = None,
                    reasoning_effort: str | None = None,
                ) -> LLMResponse:
                    del tools, reasoning_effort
                    return await self._router.chat_completion(
                        c_profile.model,
                        c_messages,
                        max_tokens=max_tokens,
                        session_id=self._sid,
                    )

            compaction_llm = _CloudCompactionClient(self.cloud_router, session_id)
        outcome = await compact_session(
            db=self.db,
            llm_client=compaction_llm,
            session=session,
            active_profile=profile,
            profile_name=profile_name,
            trigger=trigger,
            focus=focus,
            keep_recent_turns=keep_recent_turns,
            keep_recent_messages=keep_recent_messages,
            allow_mid_turn=allow_mid_turn,
            reasoning_effort=resolved_effort,
            extra_secrets=extra_secrets,
            system_prompt_chars=sys_chars,
            prompt_registry=self.prompt_registry,
        )
        if outcome.compacted and not preserve_read_files:
            self.clear_read_files(session_id)
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        tool_name = "session.auto_compact" if trigger == "auto" else "session.manual_compact"
        self.db.record_audit_event(
            session_id=session_id,
            tool_name=tool_name,
            arguments={"focus": focus, "keep_recent_turns": keep_recent_turns, "trigger": trigger},
            policy_tier="tier_0_read_only",
            decision="auto_allow",
            approval_status="auto_allowed",
            result_summary=json.dumps(
                {
                    "compacted": outcome.compacted,
                    "tokens_before": outcome.tokens_before,
                    "tokens_after": outcome.tokens_after,
                    "messages_compacted": outcome.messages_compacted,
                    "tool_outputs_pruned": outcome.tool_outputs_pruned,
                }
            ),
            duration_ms=elapsed_ms,
            event_scope="system_ops",
            action_type="system",
            target_resource=extract_target_resource(
                tool_name,
                {"focus": focus, "trigger": trigger},
                extra_secrets=extra_secrets,
            ),
            model_profile=profile_name,
        )
        await _emit(
            on_event,
            "context_compacted",
            {
                "session_id": session_id,
                "compacted": outcome.compacted,
                "reason": outcome.reason,
                "trigger": trigger,
                "mid_turn": mid_turn,
                "tokens_before": outcome.tokens_before,
                "tokens_after": outcome.tokens_after,
                "messages_compacted": outcome.messages_compacted,
                "tool_outputs_pruned": outcome.tool_outputs_pruned,
                "compaction": asdict(outcome.compaction)
                if outcome.compaction is not None
                else None,
                "context_usage": asdict(outcome.context_usage),
            },
        )
        return outcome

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

    def _discover_catalog_tools(
        self,
        *,
        allow_subagent_delegate: bool = False,
    ) -> tuple[dict[str, dict[str, Any]], dict[str, list[tuple[str, str, dict[str, Any]]]]]:
        """Collect policy-allowed OpenAI tool schemas grouped by canonical name and namespace."""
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

        builtin_schemas: list[dict[str, Any]] = [
            TOOLS_ACTIVATE_TOOL_SCHEMA,
            VISION_INSPECT_TOOL_SCHEMA,
            *MEMORY_TOOL_SCHEMAS,
            *SKILL_TOOL_SCHEMAS,
            *DATA_TOOL_SCHEMAS,
            *CLOUD_TOOL_SCHEMAS,
        ]
        if allow_subagent_delegate:
            builtin_schemas.append(SUBAGENT_DELEGATE_TOOL_SCHEMA)
        existing_wires = {(item.get("function") or {}).get("name") for item in filtered}
        has_hub_browser = any(
            isinstance(w, str) and w.startswith("browser__") for w in existing_wires
        )
        if not has_hub_browser:
            builtin_schemas.extend(BROWSER_TOOL_SCHEMAS)
        for schema in builtin_schemas:
            wire = (schema.get("function") or {}).get("name")
            if not isinstance(wire, str) or wire in existing_wires:
                continue
            try:
                canonical = wire_to_canonical_name(wire)
            except ValueError:
                continue
            if not allow_subagent_delegate and canonical == "subagent.delegate":
                continue
            if canonical in allowed_names:
                filtered.append(schema)
                existing_wires.add(wire)

        by_canonical: dict[str, dict[str, Any]] = {}
        by_namespace: dict[str, list[tuple[str, str, dict[str, Any]]]] = {}
        for item in filtered:
            wire = (item.get("function") or {}).get("name")
            if not isinstance(wire, str):
                continue
            try:
                canonical = wire_to_canonical_name(wire)
            except ValueError:
                continue
            if not allow_subagent_delegate and canonical.startswith("subagent."):
                continue
            if canonical not in allowed_names:
                continue
            ns, short = canonical.split(".", 1)
            by_canonical[canonical] = item
            by_namespace.setdefault(ns, []).append((canonical, short, item))

        return by_canonical, by_namespace

    def _list_policy_filtered_tools(
        self,
        *,
        active_namespaces: set[str] | frozenset[str] | None = None,
    ) -> list[dict[str, Any]]:
        _, by_namespace = self._discover_catalog_tools()
        if active_namespaces is None:
            return [schema for entries in by_namespace.values() for _, _, schema in entries]
        return self._filter_tools_for_namespaces(by_namespace, active_namespaces)

    def _filter_tools_for_namespaces(
        self,
        by_namespace: Mapping[str, Sequence[tuple[str, str, dict[str, Any]]]],
        active_namespaces: set[str] | frozenset[str],
    ) -> list[dict[str, Any]]:
        """Return tools__activate plus full schemas for currently active namespaces."""
        tools: list[dict[str, Any]] = []
        if "tools" in by_namespace:
            tools.extend(schema for _, _, schema in by_namespace["tools"])
        for ns, entries in by_namespace.items():
            if ns == "tools" or ns not in active_namespaces:
                continue
            tools.extend(schema for _, _, schema in entries)
        return tools

    def _format_tool_catalog_block(
        self,
        by_namespace: Mapping[str, Sequence[tuple[str, str, dict[str, Any]]]],
        active_namespaces: set[str] | frozenset[str],
    ) -> str:
        """Format compact deterministic sorted server + tool-name catalog (zero schemas)."""
        lines: list[str] = []
        for ns in sorted(by_namespace.keys()):
            entries = by_namespace[ns]
            if ns in {"tools", "memory", "skills", "subagent"} or not entries:
                continue
            if ns in active_namespaces:
                lines.append(f"- {ns} ({len(entries)}, loaded)")
            else:
                names = ", ".join(sorted(short for _, short, _ in entries))
                lines.append(f"- {ns} ({len(entries)}): {names}")
        if not lines:
            return ""
        return (
            "Available toolsets (call tools__activate(servers=[...]) to load full schemas "
            "before calling):\n" + "\n".join(lines)
        )

    def _effective_pinned_namespaces(
        self,
        base_pinned: Iterable[str],
        active_namespaces: set[str],
        *,
        session_id: str | None,
    ) -> set[str]:
        pinned = {
            ns.strip()
            for ns in base_pinned
            if isinstance(ns, str)
            and ns.strip()
            and ns.strip() not in ALWAYS_ON_NAMESPACES
            and ns.strip() in active_namespaces
        }
        if "coding" in active_namespaces:
            sess = self.db.get_session(session_id) if session_id is not None else None
            client_source = getattr(sess, "client_source", "web") if sess is not None else "web"
            coding_mode = self.get_effective_coding_mode(session_id)
            if client_source == "ide" or coding_mode in {"code", "plan"}:
                pinned.add("coding")
        return pinned

    def _touch_and_enforce_namespace_cap(
        self,
        active_namespaces: set[str],
        active_ns_mru: list[str] | None,
        touched: Sequence[str],
        *,
        prompt_tier: PromptTier = "full",
        base_pinned: Iterable[str] = (),
        session_id: str | None = None,
        protect_newly_activated: Iterable[str] = (),
    ) -> list[str]:
        """Track MRU order for external namespaces and enforce LRU cap on compact tier."""
        mru = active_ns_mru if active_ns_mru is not None else []
        # Sync existing active external namespaces into MRU without losing recency order.
        for ns in sorted(active_namespaces):
            if ns not in ALWAYS_ON_NAMESPACES and ns not in mru:
                mru.append(ns)
        # Drop any namespaces no longer active.
        mru[:] = [ns for ns in mru if ns in active_namespaces and ns not in ALWAYS_ON_NAMESPACES]
        # Move touched external namespaces to the MRU end (most recently used).
        for raw in touched:
            ns = raw.strip() if isinstance(raw, str) else ""
            if not ns or ns in ALWAYS_ON_NAMESPACES or ns not in active_namespaces:
                continue
            if ns in mru:
                mru.remove(ns)
            mru.append(ns)

        if prompt_tier != "compact":
            return []

        pinned = self._effective_pinned_namespaces(
            base_pinned, active_namespaces, session_id=session_id
        )
        protected = {
            ns.strip() for ns in protect_newly_activated if isinstance(ns, str) and ns.strip()
        }
        effective_cap = max(COMPACT_MAX_ACTIVE_EXTERNAL_NAMESPACES, len(pinned))
        evicted: list[str] = []
        while (
            len([ns for ns in active_namespaces if ns not in ALWAYS_ON_NAMESPACES]) > effective_cap
        ):
            victim: str | None = None
            for cand in mru:
                if cand not in pinned and cand not in protected:
                    victim = cand
                    break
            if victim is None:
                break
            active_namespaces.discard(victim)
            if victim in mru:
                mru.remove(victim)
            evicted.append(victim)
        return evicted

    def _execute_tools_activate(
        self,
        arguments: Mapping[str, Any],
        *,
        active_namespaces: set[str],
        by_namespace: Mapping[str, Sequence[tuple[str, str, dict[str, Any]]]],
        session_id: str | None = None,
        active_ns_mru: list[str] | None = None,
        prompt_tier: PromptTier = "full",
        pinned_namespaces: Iterable[str] = (),
    ) -> str:
        """Activate 1..3 toolset namespaces for the remainder of the current turn."""
        available = [ns for ns in by_namespace if ns not in {"tools", "subagent"}]
        discoverable = [ns for ns in available if ns not in {"memory", "skills"}]

        raw_servers = arguments.get("servers")
        requested: list[str] = []
        if isinstance(raw_servers, str) and raw_servers.strip():
            requested = [raw_servers]
        elif isinstance(raw_servers, Sequence) and not isinstance(raw_servers, (bytes, bytearray)):
            requested = [str(item) for item in raw_servers if isinstance(item, str)]

        normalized_servers: list[str] = []
        unknown_servers: list[str] = []
        seen_req: set[str] = set()
        for raw in requested:
            token = raw.strip().lstrip("@").lower()
            if not token:
                continue
            if token == "web" and "web" not in by_namespace and "web_search" in by_namespace:
                token = "web_search"
            if token in seen_req:
                continue
            seen_req.add(token)
            if token in by_namespace and token not in {"tools", "subagent"}:
                normalized_servers.append(token)
            else:
                unknown_servers.append(raw.strip())

        cap_note: str | None = None
        if len(normalized_servers) > MAX_TOOLS_ACTIVATE_SERVERS:
            skipped = normalized_servers[MAX_TOOLS_ACTIVATE_SERVERS:]
            normalized_servers = normalized_servers[:MAX_TOOLS_ACTIVATE_SERVERS]
            cap_note = (
                f"Capped at {MAX_TOOLS_ACTIVATE_SERVERS} servers per call; "
                f"skipped: {', '.join(skipped)}."
            )

        raw_query = arguments.get("query")
        query = raw_query.strip() if isinstance(raw_query, str) else ""
        if query and len(normalized_servers) < MAX_TOOLS_ACTIVATE_SERVERS:
            q_lower = query.lower()
            normalized_q = "".join(ch if ch.isalnum() or ch == "_" else " " for ch in q_lower)
            tokens = [tok for tok in normalized_q.split() if tok]
            expanded_terms: list[str] = list(tokens)
            for tok in tokens:
                expanded_terms.extend(_DISCOVERY_KEYWORD_SYNONYMS.get(tok, ()))

            scored: list[tuple[int, str]] = []
            for ns in discoverable:
                if ns in normalized_servers:
                    continue
                entries = by_namespace[ns]
                score = 0
                ns_low = ns.lower()
                if q_lower == ns_low:
                    score += 20
                elif q_lower in ns_low:
                    score += 10
                for term in expanded_terms:
                    if term == ns_low:
                        score += 10
                    elif term in ns_low:
                        score += 5
                for _, short, schema in entries:
                    short_low = short.lower()
                    desc_low = str((schema.get("function") or {}).get("description") or "").lower()
                    if q_lower in short_low:
                        score += 6
                    if q_lower in desc_low:
                        score += 3
                    for term in expanded_terms:
                        if term in short_low:
                            score += 4
                        elif term in desc_low:
                            score += 2
                if score > 0:
                    scored.append((score, ns))
            scored.sort(key=lambda pair: (-pair[0], pair[1]))
            slots = MAX_TOOLS_ACTIVATE_SERVERS - len(normalized_servers)
            for _, ns in scored[:slots]:
                normalized_servers.append(ns)

        if not normalized_servers:
            if unknown_servers:
                return json.dumps(
                    {
                        "ok": False,
                        "error": f"Unknown toolset(s): {', '.join(unknown_servers)}.",
                        "available_servers": discoverable,
                    }
                )
            if query:
                return json.dumps(
                    {
                        "ok": False,
                        "error": f"No toolsets matched query {query!r}.",
                        "available_servers": discoverable,
                    }
                )
            return json.dumps(
                {
                    "ok": False,
                    "error": "Specify 1 to 3 server names in 'servers' or a keyword in 'query'.",
                    "available_servers": discoverable,
                }
            )

        activated: list[str] = []
        already_active: list[str] = []
        activated_tools: list[str] = []
        for ns in normalized_servers:
            if ns in active_namespaces:
                already_active.append(ns)
                continue
            active_namespaces.add(ns)
            activated.append(ns)
            for _, _, schema in by_namespace[ns]:
                wire = (schema.get("function") or {}).get("name")
                if isinstance(wire, str):
                    activated_tools.append(wire)

        evicted = self._touch_and_enforce_namespace_cap(
            active_namespaces,
            active_ns_mru,
            [*already_active, *activated],
            prompt_tier=prompt_tier,
            base_pinned=pinned_namespaces,
            session_id=session_id,
            protect_newly_activated=activated,
        )
        payload: dict[str, Any] = {
            "ok": True,
            "activated": activated,
            "tools": activated_tools,
            "already_active": already_active,
        }
        if evicted:
            payload["evicted"] = evicted
        if unknown_servers:
            payload["unknown_servers"] = unknown_servers
        if cap_note is not None:
            payload["note"] = cap_note
        touched_fs_ns = set(activated) | set(already_active)
        if touched_fs_ns & {"coding", "files_rag"}:
            coding_cfg = self.coding_policy_store.get()
            effective_ws = self.get_effective_workspace(session_id)
            payload["environment"] = {
                "home": str(self.policy._home_dir),
                "session_workspace": str(effective_ws) if effective_ws is not None else None,
                "allowed_roots": list(coding_cfg.allowed_directories),
                "coding_mode": self.get_effective_coding_mode(session_id),
            }
        return json.dumps(payload)

    async def _persist_last_model_id(
        self,
        session_id: str,
        model_id: str,
        *,
        emit_if_unchanged: bool = False,
    ) -> None:
        """Persist exact resolved last_model_id on the session and emit session_updated."""
        cleaned = model_id.strip()
        if not cleaned:
            return
        existing = self.db.get_session(session_id)
        changed = existing is None or existing.last_model_id != cleaned
        if not changed and not emit_if_unchanged:
            return
        self.db.update_session(session_id, last_model_id=cleaned)
        if self.session_updated_callback is not None:
            res = self.session_updated_callback(session_id)
            if inspect.isawaitable(res):
                await res

    async def _emit_with_global(
        self,
        on_event: EventCallback | None,
        event_type: str,
        payload: dict[str, Any],
    ) -> None:
        await _emit(on_event, event_type, payload)
        if getattr(on_event, "_publishes_to_event_bus", False):
            return
        if self.global_event_callback is not None and self.global_event_callback is not on_event:
            try:
                sig = inspect.signature(self.global_event_callback)
                if "exclude" in sig.parameters:
                    res = self.global_event_callback(
                        event_type,
                        payload,
                        exclude=on_event,  # type: ignore[call-arg]
                    )
                    if inspect.isawaitable(res):
                        await res
                    return
            except (TypeError, ValueError):
                pass
            await _emit(self.global_event_callback, event_type, payload)

    def get_effective_coding_mode(self, session_id: str | None) -> CodingMode:
        """Resolve effective coding mode for session_id, defaulting from CodingPolicyStore."""
        if session_id is not None:
            sess = self.db.get_session(session_id)
            if sess is not None and sess.coding_mode in {"plan", "ask", "code"}:
                return sess.coding_mode  # type: ignore[return-value]
        return self.coding_policy_store.get().default_coding_mode

    def get_effective_permission_mode(self, session_id: str | None) -> PermissionMode:
        """Resolve effective permission mode (request_review / auto / turbo) for session_id."""
        if session_id is not None:
            sess = self.db.get_session(session_id)
            if sess is not None and sess.permission_mode in {"request_review", "auto", "turbo"}:
                return sess.permission_mode  # type: ignore[return-value]
        return self.coding_policy_store.get().default_permission_mode

    def get_effective_auto_apply_edits(self, session_id: str | None) -> bool:
        """Resolve whether coding edits auto-apply with hash-verified turn checkpoints."""
        if session_id is not None:
            sess = self.db.get_session(session_id)
            if sess is not None:
                return bool(sess.auto_apply_edits)
        return bool(self.coding_policy_store.get().default_auto_apply_edits)

    def get_effective_workspace(
        self,
        session_id: str | None,
        *,
        target_path: str | None = None,
    ) -> Path | None:
        """Resolve effective workspace in priority order.

        Priority: explicit session ``workspace_path`` -> validated ``target_path`` inside
        recursive ``allowed_directories``.
        """
        from assistant_agent.coding.policy_store import is_path_within_allowed_dirs

        cfg = self.coding_policy_store.get()
        if session_id is not None:
            sess = self.db.get_session(session_id)
            if sess is not None and sess.workspace_path and sess.workspace_path.strip():
                return self._resolve_coding_path(sess.workspace_path, session_id=None)
        if target_path and target_path.strip():
            candidate = self._resolve_coding_path(target_path, session_id=None)
            if is_path_within_allowed_dirs(
                candidate,
                cfg.allowed_directories,
                protected_dirs=cfg.protected_directories,
                home_dir=self.policy._home_dir,
                repo_root=self.policy._repo_root,
            ):
                return candidate if candidate.is_dir() else candidate.parent
        return None

    @staticmethod
    def _is_destructive_command(command: str) -> bool:
        """Return True for destructive/irreversible shell commands that prompt in 'auto' mode."""
        lowered = command.strip().lower()
        patterns = (
            r"\brm\s+(?:-[a-z]*[rf]|--recursive|--force)",
            r"\bgit\s+push\b",
            r"\bgit\s+reset\s+--hard\b",
            r"\bgit\s+clean\b[^\n]*-[a-z]*f",
            r"\bgit\s+branch\s+-D\b",
            r"\bgit\s+checkout\s+--\s+\.",
            r"\bchmod\s+-R\b",
            r"\bchown\s+-R\b",
            r"\b(?:curl|wget)\b[^|]*\|\s*(?:sh|bash|zsh)\b",
            r"\b(?:killall|pkill|shred)\b",
            r"\bdd\b",
            r"\bmkfs\b",
            r"\bdrop\s+(?:table|database)\b",
        )
        return any(re.search(pat, lowered) for pat in patterns)

    def _assistant_code_binary(self) -> Path:
        candidate = (self.policy._repo_root / "bin" / "assistant-code").resolve(strict=False)
        if candidate.is_file():
            return candidate
        from assistant_agent.mcp.hub import find_repo_root

        fallback = (find_repo_root() / "bin" / "assistant-code").resolve(strict=False)
        return fallback

    def _normalize_local_tool_args(
        self,
        canonical_name: str,
        args: Mapping[str, Any],
        *,
        session_id: str | None,
    ) -> dict[str, Any]:
        sess = self.db.get_session(session_id) if session_id is not None else None
        ws = (
            sess.workspace_path
            if (sess is not None and sess.workspace_path and sess.workspace_path.strip())
            else None
        )
        return normalize_local_tool_path_args(
            canonical_name,
            args,
            home_dir=self.policy._home_dir,
            workspace_path=ws,
        )

    def _should_auto_activate_coding(
        self,
        session: Any | None,
        session_id: str | None = None,
    ) -> bool:
        """Auto-activate ``coding`` on Turn 1 for IDE, attached workspace, or Code/Plan mode."""
        sess = session
        if sess is None and session_id is not None:
            sess = self.db.get_session(session_id)
        if sess is None:
            return False
        client_source = getattr(sess, "client_source", "web") or "web"
        if client_source == "ide":
            return True
        ws = getattr(sess, "workspace_path", None)
        if isinstance(ws, str) and ws.strip():
            return True
        coding_mode = getattr(sess, "coding_mode", None)
        if coding_mode not in {"plan", "ask", "code"}:
            coding_mode = self.coding_policy_store.get().default_coding_mode
        return coding_mode in {"code", "plan"}

    def _build_unregistered_tool_hint(
        self,
        requested_name: str,
        *,
        catalog_by_namespace: Mapping[str, Sequence[tuple[str, str, dict[str, Any]]]],
        active_namespaces: set[str] | frozenset[str],
        fallback_reason: str,
    ) -> str:
        """Return an actionable fail-closed hint when a tool name matches a known MCP tool."""
        cleaned = requested_name.strip()
        if not cleaned:
            return fallback_reason
        if "__" in cleaned:
            basename = cleaned.rsplit("__", 1)[-1]
        elif "." in cleaned:
            basename = cleaned.rsplit(".", 1)[-1]
        else:
            basename = cleaned
        base_low = basename.lower()
        if not base_low:
            return fallback_reason

        matches: list[tuple[str, str]] = []
        for ns in sorted(catalog_by_namespace.keys()):
            for _canon, short, schema in catalog_by_namespace[ns]:
                if short.lower() == base_low:
                    wire = (schema.get("function") or {}).get("name")
                    wire_name = wire if isinstance(wire, str) and wire else f"{ns}__{short}"
                    matches.append((ns, wire_name))

        if not matches:
            return fallback_reason

        active_matches = [pair for pair in matches if pair[0] in active_namespaces]
        if active_matches:
            if len(active_matches) == 1:
                wire = active_matches[0][1]
                return f"Tool '{cleaned}' is not registered; use the fully qualified name '{wire}'."
            names = ", ".join(f"'{wire}'" for _, wire in active_matches)
            return (
                f"Tool '{cleaned}' is not registered; use one of the fully qualified names: "
                f"{names}."
            )

        if len(matches) == 1:
            ns, wire = matches[0]
            return (
                f"Tool '{cleaned}' is not active. Call tools__activate(servers=['{ns}']) "
                f"and invoke '{wire}'."
            )
        namespaces = sorted({ns for ns, _ in matches})
        ns_arg = ", ".join(f"'{ns}'" for ns in namespaces)
        wires = ", ".join(f"'{wire}'" for _, wire in matches)
        return (
            f"Tool '{cleaned}' is not active. Call tools__activate(servers=[{ns_arg}]) "
            f"and invoke one of: {wires}."
        )

    def _resolve_coding_path(self, raw_path: str, *, session_id: str | None = None) -> Path:
        cleaned = unredact_local_path(raw_path, home_dir=self.policy._home_dir).strip()
        home = self.policy._home_dir.resolve(strict=False)
        if cleaned == "~":
            return home
        if cleaned.startswith("~/"):
            return (home / cleaned[2:]).resolve(strict=False)
        p = Path(cleaned)
        if p.is_absolute():
            return p.resolve(strict=False)
        base: Path | None = None
        if session_id is not None:
            sess = self.db.get_session(session_id)
            if sess is not None and sess.workspace_path and sess.workspace_path.strip():
                base = self._resolve_coding_path(sess.workspace_path, session_id=None)
        if base is None:
            base = home
        return (base / p).resolve(strict=False)

    def _is_inside_session_workspace(
        self,
        raw_path: str,
        *,
        session_id: str | None = None,
    ) -> bool:
        from assistant_agent.coding.policy_store import is_path_within_protected_dirs

        cfg = self.coding_policy_store.get()
        target_resolved = self._resolve_coding_path(raw_path, session_id=session_id)
        if is_path_within_protected_dirs(
            target_resolved,
            cfg.protected_directories,
            home_dir=self.policy._home_dir,
            repo_root=self.policy._repo_root,
        ):
            return False
        ws_candidate: str | None = None
        if session_id is not None:
            sess = self.db.get_session(session_id)
            if sess is not None and sess.workspace_path and sess.workspace_path.strip():
                ws_candidate = sess.workspace_path
        if not ws_candidate or not ws_candidate.strip():
            return False
        ws_resolved = self._resolve_coding_path(ws_candidate, session_id=None)
        return target_resolved == ws_resolved or target_resolved.is_relative_to(ws_resolved)

    def _approved_coding_roots(self, session_id: str | None) -> list[str]:
        cfg = self.coding_policy_store.get()
        roots: list[str] = []
        if session_id is not None:
            sess = self.db.get_session(session_id)
            if sess is not None and sess.workspace_path and sess.workspace_path.strip():
                roots.append(sess.workspace_path)
        roots.extend(cfg.allowed_directories)
        return roots

    def _run_assistant_code_check(self, sub_args: list[str]) -> dict[str, Any]:
        import subprocess

        binary = self._assistant_code_binary()
        if not binary.is_file():
            return {"verdict": "blocked", "decision": "block", "reason": f"Missing {binary}"}
        try:
            proc = subprocess.run(
                [str(binary), *sub_args],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=10.0,
                check=False,
            )
            parsed = json.loads(proc.stdout) if proc.stdout.strip() else {}
            if isinstance(parsed, dict):
                return parsed
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            return {"verdict": "blocked", "decision": "block", "reason": str(exc)}
        return {"verdict": "blocked", "decision": "block", "reason": "Empty policy response"}

    def _check_coding_command_policy(self, command: str, cwd: Path) -> dict[str, Any]:
        policy_path = self.coding_policy_store.path
        return self._run_assistant_code_check(
            [
                "check-command",
                "--policy",
                str(policy_path),
                "--command",
                command,
                "--cwd",
                str(cwd),
            ]
        )

    def _check_coding_path_policy(
        self, raw_path: str, op: Literal["read", "write"]
    ) -> dict[str, Any]:
        policy_path = self.coding_policy_store.path
        return self._run_assistant_code_check(
            [
                "check-path",
                "--policy",
                str(policy_path),
                "--path",
                raw_path,
                "--op",
                op,
            ]
        )

    def _record_coding_history(
        self,
        *,
        command: str,
        cwd: str,
        exit_code: int,
        duration_ms: int,
        decision: str,
        sandboxed: bool,
    ) -> None:
        try:
            self.coding_history_store.record(
                command=command,
                cwd=cwd,
                exit_code=exit_code,
                duration_ms=duration_ms,
                decision=decision,
                sandboxed=sandboxed,
            )
        except Exception as exc:  # pragma: no cover - defensive logging
            logger.warning("Failed to record coding command history: %s", exc)

    def _check_missing_session_workspace(self, session_id: str | None) -> dict[str, Any] | None:
        """Fail fast when a session is bound to a workspace directory that no longer exists."""
        if session_id is None:
            return None
        sess = self.db.get_session(session_id)
        if sess is None:
            return None
        raw_ws = getattr(sess, "workspace_path", None)
        if not isinstance(raw_ws, str) or not raw_ws.strip():
            return None
        clean_ws = raw_ws.strip()
        resolved_ws = self._resolve_coding_path(clean_ws, session_id=None)
        try:
            exists = resolved_ws.is_dir()
        except OSError:
            exists = False
        if exists:
            return None
        return {
            "ok": False,
            "error": (
                f"Workspace directory '{clean_ws}' no longer exists on disk. "
                "Open an existing folder, recreate the directory, or detach the workspace."
            ),
            "code": "workspace_missing",
        }

    def _evaluate_coding_gate(
        self,
        canonical_name: str,
        args: Mapping[str, Any],
        *,
        session_id: str | None,
    ) -> tuple[Literal["allow", "deny", "approve"], dict[str, Any] | None, str]:
        """Apply Plan/Ask/Code mode + permission_mode + assistant-policy checks for coding.*."""
        from assistant_agent.coding.policy_store import (
            is_path_within_allowed_dirs,
            is_path_within_protected_dirs,
        )

        missing_ws = self._check_missing_session_workspace(session_id)
        if missing_ws is not None:
            return "deny", missing_ws, ""

        coding_mode = self.get_effective_coding_mode(session_id)
        permission_mode = self.get_effective_permission_mode(session_id)
        cfg = self.coding_policy_store.get()
        approved_roots = self._approved_coding_roots(session_id)

        if canonical_name in {
            "coding.code_read",
            "coding.code_glob",
            "coding.code_grep",
            "coding.code_bg_logs",
            "coding.code_bg_stop",
        }:
            return "allow", None, ""

        if canonical_name in {"coding.code_mkdir", "coding.code_edit", "coding.code_write"}:
            raw_path = str(args.get("path") or "").strip()
            if not raw_path:
                return "deny", {"ok": False, "error": "Missing required 'path' argument"}, ""
            resolved_path = self._resolve_coding_path(raw_path, session_id=session_id)
            resolved_str = str(resolved_path)
            # Protected Blocklist ALWAYS runs FIRST (even in 'turbo' mode) and catches symlinks.
            if is_path_within_protected_dirs(
                raw_path,
                cfg.protected_directories,
                home_dir=self.policy._home_dir,
                repo_root=self.policy._repo_root,
            ) or is_path_within_protected_dirs(
                resolved_path,
                cfg.protected_directories,
                home_dir=self.policy._home_dir,
                repo_root=self.policy._repo_root,
            ):
                return (
                    "deny",
                    {
                        "ok": False,
                        "blocked": True,
                        "error": (
                            f"Path {raw_path!r} is blocked by the immutable Protected Blocklist."
                        ),
                    },
                    "",
                )
            path_verdict = self._check_coding_path_policy(resolved_str, "write")
            if path_verdict.get("verdict") == "blocked":
                return (
                    "deny",
                    {
                        "ok": False,
                        "blocked": True,
                        "error": str(path_verdict.get("reason") or "Path blocked by coding policy"),
                    },
                    "",
                )
            if coding_mode == "plan":
                return (
                    "deny",
                    {
                        "ok": False,
                        "error": (
                            f"Blocked in Plan mode: {canonical_name} cannot modify disk. "
                            "Switch to Ask or Code mode to apply changes."
                        ),
                    },
                    "",
                )
            inside_ws = self._is_inside_session_workspace(raw_path, session_id=session_id)
            # When an explicit session workspace_path is pinned, restrict auto/turbo scope to it;
            # otherwise recursive allowed_directories apply.
            sess = self.db.get_session(session_id) if session_id is not None else None
            has_session_ws = bool(
                sess is not None and sess.workspace_path and sess.workspace_path.strip()
            )
            scope_roots = (
                [sess.workspace_path]
                if (has_session_ws and sess is not None and sess.workspace_path)
                else approved_roots
            )
            inside_scope = is_path_within_allowed_dirs(
                resolved_path,
                scope_roots,
                protected_dirs=cfg.protected_directories,
                home_dir=self.policy._home_dir,
                repo_root=self.policy._repo_root,
            )
            if coding_mode == "code":
                if permission_mode == "turbo" and inside_scope:
                    return "allow", None, ""
                if permission_mode == "auto" and inside_scope:
                    return "allow", None, ""
                if permission_mode == "request_review" and inside_ws:
                    return "allow", None, ""
            preview = {
                "kind": "coding_write",
                "tool_name": canonical_name,
                "path": resolved_str,
                "inside_workspace": inside_ws,
                "coding_mode": coding_mode,
                "permission_mode": permission_mode,
                "suggested_pattern": str(Path(resolved_str).parent),
                "choices": ["allow_once", "always_allow", "deny_once", "block"],
            }
            return (
                "approve",
                preview,
                json.dumps(preview, indent=2),
            )

        if canonical_name in {"coding.code_run", "coding.code_bg_start"}:
            command = str(args.get("command") or "").strip()
            if not command:
                return "deny", {"ok": False, "error": "Missing required 'command' argument"}, ""
            raw_cwd = args.get("cwd")
            if isinstance(raw_cwd, str) and raw_cwd.strip():
                cwd_path = self._resolve_coding_path(raw_cwd, session_id=session_id)
            else:
                eff_ws = self.get_effective_workspace(session_id)
                cwd_path = (
                    eff_ws if eff_ws is not None else self.policy._home_dir.resolve(strict=False)
                )
            if is_path_within_protected_dirs(
                cwd_path,
                cfg.protected_directories,
                home_dir=self.policy._home_dir,
                repo_root=self.policy._repo_root,
            ):
                reason = f"Command cwd {str(cwd_path)!r} is inside a protected directory."
                self._record_coding_history(
                    command=command,
                    cwd=str(cwd_path),
                    exit_code=126,
                    duration_ms=0,
                    decision="blocked",
                    sandboxed=True,
                )
                return "deny", {"ok": False, "blocked": True, "error": reason}, ""
            cmd_dec = self._check_coding_command_policy(command, cwd_path)
            dec_kind = cmd_dec.get("decision")
            if dec_kind == "block":
                reason = str(cmd_dec.get("reason") or "Command blocked by coding policy")
                self._record_coding_history(
                    command=command,
                    cwd=str(cwd_path),
                    exit_code=126,
                    duration_ms=0,
                    decision="blocked",
                    sandboxed=True if permission_mode == "turbo" else cfg.sandbox_enabled,
                )
                return "deny", {"ok": False, "blocked": True, "error": reason}, ""
            allow_network = args.get("allow_network") is True
            needs_one_shot_network_approval = (
                canonical_name == "coding.code_run"
                and allow_network
                and not cfg.sandbox_network_enabled
            )
            if needs_one_shot_network_approval:
                if coding_mode == "plan" and dec_kind != "allow":
                    self._record_coding_history(
                        command=command,
                        cwd=str(cwd_path),
                        exit_code=126,
                        duration_ms=0,
                        decision="plan_blocked",
                        sandboxed=cfg.sandbox_enabled,
                    )
                    return (
                        "deny",
                        {
                            "ok": False,
                            "error": (
                                f"Blocked in Plan mode: non-read-only command '{command}' "
                                "is not allowed."
                            ),
                        },
                        "",
                    )
                # Hard security ceiling: one-shot network override ALWAYS requires explicit
                # approval when global sandbox_network_enabled is false, even in auto or turbo.
                preview = {
                    "kind": "coding_network",
                    "tool_name": canonical_name,
                    "summary": "Allow one-time network access for this sandboxed command",
                    "command": command,
                    "cwd": str(cwd_path),
                    "allow_network": True,
                    "sandboxed": True if permission_mode == "turbo" else cfg.sandbox_enabled,
                    "coding_mode": coding_mode,
                    "permission_mode": permission_mode,
                    "choices": ["allow_once", "deny_once"],
                }
                return (
                    "approve",
                    preview,
                    json.dumps(preview, indent=2),
                )
            if dec_kind == "allow":
                if canonical_name == "coding.code_bg_start" and coding_mode == "plan":
                    return (
                        "deny",
                        {
                            "ok": False,
                            "error": (
                                "Blocked in Plan mode: code_bg_start cannot launch processes. "
                                "Switch to Ask or Code mode."
                            ),
                        },
                        "",
                    )
                return "allow", None, ""
            if coding_mode == "plan":
                self._record_coding_history(
                    command=command,
                    cwd=str(cwd_path),
                    exit_code=126,
                    duration_ms=0,
                    decision="plan_blocked",
                    sandboxed=cfg.sandbox_enabled,
                )
                return (
                    "deny",
                    {
                        "ok": False,
                        "error": (
                            f"Blocked in Plan mode: non-read-only command '{command}' "
                            "is not allowed."
                        ),
                    },
                    "",
                )
            sess = self.db.get_session(session_id) if session_id is not None else None
            has_session_ws = bool(
                sess is not None and sess.workspace_path and sess.workspace_path.strip()
            )
            scope_roots = (
                [sess.workspace_path]
                if (has_session_ws and sess is not None and sess.workspace_path)
                else approved_roots
            )
            cwd_in_scope = is_path_within_allowed_dirs(
                cwd_path,
                scope_roots,
                protected_dirs=cfg.protected_directories,
                home_dir=self.policy._home_dir,
                repo_root=self.policy._repo_root,
            )
            if permission_mode == "turbo" and cwd_in_scope:
                # Hard ceiling: turbo keeps bwrap sandbox strictly enforced.
                return "allow", None, ""
            if (
                permission_mode == "auto"
                and cwd_in_scope
                and not self._is_destructive_command(command)
            ):
                return "allow", None, ""
            suggested = str(cmd_dec.get("suggested_pattern") or command)
            preview = {
                "kind": "coding_command",
                "tool_name": canonical_name,
                "command": command,
                "cwd": str(cwd_path),
                "matched_commands": list(cmd_dec.get("matched_commands") or [command]),
                "suggested_pattern": suggested,
                "sandboxed": True if permission_mode == "turbo" else cfg.sandbox_enabled,
                "coding_mode": coding_mode,
                "permission_mode": permission_mode,
                "choices": ["allow_once", "always_allow", "deny_once", "block"],
            }
            return (
                "approve",
                preview,
                json.dumps(preview, indent=2),
            )

        return "allow", None, ""

    def canonicalize_coding_path(self, raw_path: str, *, session_id: str | None = None) -> str:
        """Resolve a workspace-relative or absolute coding path to its canonical string."""
        return str(self._resolve_coding_path(raw_path, session_id=session_id))

    def mark_file_read(
        self,
        session_id: str | None,
        raw_path: str,
        *,
        read_files_override: set[str] | None = None,
    ) -> str | None:
        """Record a successfully read or written file in the active read-before-edit set."""
        cleaned = raw_path.strip() if isinstance(raw_path, str) else ""
        if not cleaned:
            return None
        canonical = self.canonicalize_coding_path(cleaned, session_id=session_id)
        if read_files_override is not None:
            read_files_override.add(canonical)
        else:
            self._read_files_by_session.setdefault(session_id or "default", set()).add(canonical)
        return canonical

    def clear_read_files(
        self,
        session_id: str | None = None,
        *,
        paths: Iterable[str] | None = None,
    ) -> None:
        """Clear read-before-edit tracking for a session (or specific reverted paths)."""
        if paths is None:
            if session_id is None:
                self._read_files_by_session.clear()
            else:
                self._read_files_by_session.pop(session_id, None)
            return
        targets = {
            self.canonicalize_coding_path(str(p), session_id=session_id)
            for p in paths
            if isinstance(p, str) and p.strip()
        }
        if not targets:
            return
        if session_id is None:
            for tracked in self._read_files_by_session.values():
                tracked.difference_update(targets)
        else:
            tracked = self._read_files_by_session.get(session_id)
            if tracked is not None:
                tracked.difference_update(targets)

    def check_read_before_edit(
        self,
        raw_path: str,
        *,
        session_id: str | None = None,
        read_files_override: set[str] | None = None,
    ) -> dict[str, Any] | None:
        """Return a structured non-policy error if editing an unread existing file."""
        cleaned = raw_path.strip() if isinstance(raw_path, str) else ""
        if not cleaned:
            return None
        resolved = self._resolve_coding_path(cleaned, session_id=session_id)
        if not resolved.exists():
            return None
        tracked = (
            read_files_override
            if read_files_override is not None
            else self._read_files_by_session.get(session_id or "default", set())
        )
        if str(resolved) not in tracked:
            return {
                "ok": False,
                "error": "read_before_edit_required",
                "message": (
                    "Read this file with code_read first to inspect exact lines before "
                    "calling code_edit."
                ),
            }
        return None

    async def _execute_coding_tool_tracked(
        self,
        canonical_name: str,
        arguments: dict[str, Any],
        *,
        session_id: str | None,
        run_id: str,
        decision_label: str,
        on_event: EventCallback | None,
        read_files_override: set[str] | None = None,
        turn_file_edits: dict[str, dict[str, Any]] | None = None,
    ) -> str:
        """Execute a coding.* MCP tool with checkpoints (auto-apply) or staged diffs."""
        missing_ws = self._check_missing_session_workspace(session_id)
        if missing_ws is not None:
            return json.dumps(missing_ws)

        cfg = self.coding_policy_store.get()
        permission_mode = self.get_effective_permission_mode(session_id)
        auto_apply = self.get_effective_auto_apply_edits(session_id)
        effective_auto_apply = auto_apply or (permission_mode == "turbo")
        pre_edit: tuple[bool, bytes | None, str | None] | None = None
        target_path: Path | None = None
        checkpoint_session_id = session_id or "default"
        if canonical_name in {"coding.code_edit", "coding.code_write"}:
            raw_path = str(arguments.get("path") or "").strip()
            if raw_path:
                target_path = self._resolve_coding_path(raw_path, session_id=session_id)
                pre_edit = self.coding_staging.capture_pre_edit(target_path)
                if effective_auto_apply:
                    existed_pre, pre_bytes_pre, _sha_pre = pre_edit
                    self.coding_checkpoints.capture_pre_turn_file(
                        session_id=checkpoint_session_id,
                        turn_id=run_id,
                        target_path=target_path,
                        existed=existed_pre,
                        pre_bytes=pre_bytes_pre,
                    )

        # Hard ceiling: turbo mode never disables bwrap sandbox isolation.
        exec_arguments = dict(arguments)
        if permission_mode == "turbo" and canonical_name in {
            "coding.code_run",
            "coding.code_bg_start",
        }:
            exec_arguments["_require_sandbox"] = True
        needs_one_shot_network_gate = (
            canonical_name == "coding.code_run"
            and exec_arguments.get("allow_network") is True
            and not cfg.sandbox_network_enabled
        )
        if (
            decision_label == "auto_allowed"
            and not needs_one_shot_network_gate
            and canonical_name
            in {
                "coding.code_mkdir",
                "coding.code_write",
                "coding.code_edit",
                "coding.code_bg_start",
                "coding.code_run",
            }
        ):
            exec_arguments["_approved_once"] = True

        t0 = time.perf_counter()
        raw_output = await self.mcp_hub.call_tool(canonical_name, exec_arguments)
        elapsed_ms = int((time.perf_counter() - t0) * 1000)

        try:
            parsed = json.loads(raw_output)
        except ValueError:
            parsed = None

        if (
            isinstance(parsed, dict)
            and parsed.get("ok") is True
            and canonical_name in {"coding.code_read", "coding.code_write"}
        ):
            self.mark_file_read(
                session_id,
                str(arguments.get("path") or ""),
                read_files_override=read_files_override,
            )
            out_path_raw = parsed.get("path")
            if isinstance(out_path_raw, str) and out_path_raw.strip():
                self.mark_file_read(
                    session_id,
                    out_path_raw,
                    read_files_override=read_files_override,
                )

        if (
            isinstance(parsed, dict)
            and parsed.get("ok") is True
            and canonical_name in {"coding.code_edit", "coding.code_write"}
            and target_path is not None
            and pre_edit is not None
        ):
            resolved_out_path = parsed.get("path") or target_path
            canon_resolved_str = str(Path(resolved_out_path).expanduser().resolve(strict=False))
            sha_after = str(parsed.get("sha256_after") or "")
            existed_before, pre_bytes, sha_before = pre_edit
            from assistant_agent.coding.diff_stats import (
                compute_rel_path,
                decode_text_safe,
            )

            eff_ws = self.get_effective_workspace(session_id)
            rel_path_str = compute_rel_path(canon_resolved_str, eff_ws)
            before_text = decode_text_safe(pre_bytes) if existed_before else None
            after_text: str | None = None
            resolved_file_obj = Path(canon_resolved_str)
            if resolved_file_obj.is_file() and not resolved_file_obj.is_symlink():
                try:
                    after_text = decode_text_safe(resolved_file_obj.read_bytes())
                except OSError:
                    after_text = None

            if turn_file_edits is not None:
                existing_edit = turn_file_edits.get(canon_resolved_str)
                if existing_edit is None:
                    turn_file_edits[canon_resolved_str] = {
                        "path": canon_resolved_str,
                        "rel_path": rel_path_str,
                        "existed_before": bool(existed_before),
                        "before_text": before_text,
                        "after_text": after_text,
                    }
                else:
                    existing_edit["after_text"] = after_text

            if effective_auto_apply:
                cp = self.coding_checkpoints.record_post_write(
                    session_id=checkpoint_session_id,
                    turn_id=run_id,
                    target_path=resolved_out_path,
                    post_sha256=sha_after or None,
                )
                if session_id:
                    self.db.upsert_unreviewed_file_change(
                        session_id=session_id,
                        canonical_path=canon_resolved_str,
                        rel_path=rel_path_str,
                        existed_before=bool(existed_before),
                        content_before=before_text,
                        sha256_before=sha_before,
                        after_text=after_text,
                        turn_id=run_id,
                    )
                    unrev_count = len(self.db.list_unreviewed_file_changes(session_id))
                    await self._emit_with_global(
                        on_event,
                        "session_changes_updated",
                        {
                            "session_id": session_id,
                            "action": "updated",
                            "path": canon_resolved_str,
                            "unreviewed_count": unrev_count,
                        },
                    )
                await self._emit_with_global(
                    on_event,
                    "checkpoint_created",
                    {
                        "session_id": checkpoint_session_id,
                        "turn_id": cp.turn_id,
                        "created_at": cp.created_at,
                        "path": canon_resolved_str,
                        "files_count": len(cp.files),
                    },
                )
            else:
                op_kind: Literal["create", "edit", "write"] = (
                    "edit"
                    if canonical_name == "coding.code_edit"
                    else ("create" if bool(parsed.get("created")) else "write")
                )
                diff_text = str(parsed.get("diff") or "")
                staged = self.coding_staging.stage_change(
                    run_id=run_id,
                    session_id=session_id,
                    path=resolved_out_path,
                    operation=op_kind,
                    existed_before=existed_before,
                    pre_edit_bytes=pre_bytes,
                    sha256_before=sha_before,
                    sha256_after=sha_after,
                    unified_diff=diff_text,
                )
                await self._emit_with_global(
                    on_event,
                    "coding_pending_changes_updated",
                    {
                        "action": "staged",
                        "change_id": staged.change_id,
                        "session_id": session_id,
                        "path": staged.path,
                        "pending_count": len(self.coding_staging.list_changes()),
                    },
                )

        if canonical_name in {"coding.code_run", "coding.code_bg_start"}:
            cmd = str(arguments.get("command") or "")
            raw_cwd = arguments.get("cwd")
            eff_ws = self.get_effective_workspace(session_id)
            cwd_str = (
                str(parsed.get("cwd"))
                if isinstance(parsed, dict) and parsed.get("cwd")
                else (
                    str(raw_cwd)
                    if isinstance(raw_cwd, str) and raw_cwd.strip()
                    else (str(eff_ws) if eff_ws is not None else str(self.policy._home_dir))
                )
            )
            exit_code = (
                int(parsed.get("exit_code"))
                if isinstance(parsed, dict) and isinstance(parsed.get("exit_code"), int)
                else (0 if isinstance(parsed, dict) and parsed.get("ok") else 1)
            )
            dur = (
                int(parsed.get("duration_ms"))
                if isinstance(parsed, dict) and isinstance(parsed.get("duration_ms"), int)
                else elapsed_ms
            )
            sandboxed = (
                bool(parsed.get("sandboxed"))
                if isinstance(parsed, dict) and "sandboxed" in parsed
                else (True if permission_mode == "turbo" else cfg.sandbox_enabled)
            )
            self._record_coding_history(
                command=cmd,
                cwd=cwd_str,
                exit_code=exit_code,
                duration_ms=dur,
                decision=decision_label,
                sandboxed=sandboxed,
            )

        return raw_output

    def _should_wrap_untrusted_mcp_output(self, canonical_name: str) -> bool:
        if "." not in canonical_name:
            return False
        server_id, _ = canonical_name.split(".", 1)
        if server_id in RESERVED_SERVER_IDS or server_id == "cloud":
            return False
        try:
            rec = self.custom_mcp_registry.get_server(server_id)
        except Exception:
            rec = None
        if rec is not None:
            return bool(rec.untrusted_output)
        is_untrusted = getattr(self.mcp_hub, "is_untrusted_server", None)
        if callable(is_untrusted):
            return bool(is_untrusted(server_id))
        return False

    async def _execute_tool(
        self,
        canonical_name: str,
        arguments: dict[str, Any],
        *,
        session_id: str | None = None,
        prefer_web_llm: bool = False,
        preferred_web_llm_site: WebLlmSiteId | None = None,
        on_event: EventCallback | None = None,
        extra_allowed_domains: Sequence[str] | None = None,
        workspace_trusted_override: bool | None = None,
    ) -> str:
        if canonical_name.startswith("browser."):
            connected = (
                self.mcp_hub.list_connected_servers()
                if hasattr(self.mcp_hub, "list_connected_servers")
                else {}
            )
            if isinstance(connected, dict) and "browser" in connected:
                return await self.mcp_hub.call_tool(canonical_name, arguments)

            if canonical_name == "browser.run_task":
                task_text = str(arguments.get("task") or "").strip()
                url_hint = arguments.get("url")
                if (
                    isinstance(url_hint, str)
                    and url_hint.strip()
                    and url_hint.strip() not in task_text
                ):
                    task_text = f"Start at {url_hint.strip()} and complete: {task_text}"
                raw_max_steps = arguments.get("max_steps")
                max_steps = (
                    int(raw_max_steps)
                    if isinstance(raw_max_steps, int) and not isinstance(raw_max_steps, bool)
                    else None
                )

                async def _forward_step(step_payload: dict[str, Any]) -> None:
                    await _emit(on_event, "browser_subagent_step", step_payload)

                state, res = await self.browser_service.start_subagent_task(
                    task_text,
                    session_id=session_id,
                    max_steps=max_steps,
                    on_step=_forward_step if on_event is not None else None,
                    extra_allowed_domains=extra_allowed_domains,
                )
                if res.status == "awaiting_approval" and res.pending_approval is not None:
                    raise _BrowserPauseRequired(state=state, result=res)
                return json.dumps(
                    {
                        "ok": res.status
                        in {"completed", "checkpoint_reached", "takeover_requested"},
                        "status": res.status,
                        "run_id": res.run_id,
                        "steps_completed": res.steps_completed,
                        "step_limit": res.step_limit,
                        "current_url": res.current_url,
                        "summary": res.summary,
                        "error": res.error,
                    }
                )

            try:
                return await self.browser_service.execute_direct_tool(
                    canonical_name,
                    arguments,
                    session_id=session_id,
                    extra_allowed_domains=extra_allowed_domains,
                )
            except BrowserDomainApprovalRequiredError as exc:
                raise _BrowserDirectDomainPauseRequired(
                    canonical_name=canonical_name,
                    arguments=arguments,
                    exc=exc,
                ) from exc
            except BrowserDomainBlockedError as exc:
                return json.dumps(
                    {
                        "ok": False,
                        "blocked": True,
                        "domain": exc.domain,
                        "url": exc.url,
                        "error": str(exc),
                    }
                )

        if canonical_name == "vision.inspect_image":
            raw_prompt = arguments.get("prompt")
            prompt = (
                raw_prompt
                if isinstance(raw_prompt, str) and raw_prompt.strip()
                else (
                    self.vision_inspector.default_prompt()
                    if hasattr(self.vision_inspector, "default_prompt")
                    else DEFAULT_VISION_PROMPT
                )
            )
            result = await self.vision_inspector.inspect_image(
                path=str(arguments.get("path", "")),
                prompt=prompt,
                dry_run=bool(arguments.get("dry_run", False)),
            )
            return json.dumps(result)
        if canonical_name == "memory.search":
            query = str(arguments.get("query", "")).strip()
            memory_type = arguments.get("memory_type")
            raw_limit = arguments.get("limit", 5)
            limit = (
                int(raw_limit)
                if isinstance(raw_limit, int) and not isinstance(raw_limit, bool)
                else 5
            )
            try:
                hits = await self.memory_manager.search_memories(
                    query,
                    memory_type=str(memory_type) if isinstance(memory_type, str) else None,
                    limit=max(1, min(10, limit)),
                )
            except MemoryValidationError as exc:
                return json.dumps({"ok": False, "error": str(exc)})
            return json.dumps(
                {
                    "ok": True,
                    "count": len(hits),
                    "memories": [
                        {
                            "id": m.id,
                            "memory_type": m.memory_type,
                            "content": m.content,
                            "tags": list(m.tags),
                            "importance": m.importance,
                            "score": m.score,
                            "retrieval_mode": m.retrieval_mode,
                        }
                        for m in hits
                    ],
                }
            )
        if canonical_name == "memory.save":
            content = str(arguments.get("content", ""))
            memory_type = str(arguments.get("memory_type") or "semantic")
            tags = arguments.get("tags") if isinstance(arguments.get("tags"), list) else None
            raw_imp = arguments.get("importance", 3)
            importance = (
                int(raw_imp) if isinstance(raw_imp, int) and not isinstance(raw_imp, bool) else 3
            )
            try:
                saved = await self.memory_manager.save_memory(
                    memory_type=memory_type,
                    content=content,
                    tags=tags,
                    source="assistant_tool",
                    session_id=session_id,
                    importance=importance,
                )
            except (MemorySecretRejectedError, MemoryValidationError) as exc:
                return json.dumps({"ok": False, "rejected": True, "error": str(exc)})
            return json.dumps(
                {
                    "ok": True,
                    "memory": {
                        "id": saved.id,
                        "memory_type": saved.memory_type,
                        "content": saved.content,
                        "tags": list(saved.tags),
                        "importance": saved.importance,
                    },
                }
            )
        if canonical_name == "memory.forget":
            query = str(arguments.get("query", ""))
            memory_type = arguments.get("memory_type")
            raw_limit = arguments.get("limit", 3)
            limit = (
                int(raw_limit)
                if isinstance(raw_limit, int) and not isinstance(raw_limit, bool)
                else 3
            )
            try:
                removed = self.memory_manager.forget_by_query(
                    query,
                    memory_type=str(memory_type) if isinstance(memory_type, str) else None,
                    limit=max(1, min(10, limit)),
                )
            except MemoryValidationError as exc:
                return json.dumps({"ok": False, "error": str(exc)})
            return json.dumps(
                {
                    "ok": True,
                    "forgotten_count": len(removed),
                    "forgotten_ids": [m.id for m in removed],
                }
            )
        if canonical_name == "skills.load":
            slug = str(arguments.get("slug", "")).strip()
            try:
                view = self._resolve_session_workspace_context(
                    session_id,
                    workspace_trusted_override=workspace_trusted_override,
                )
                detail = view.load_skill(slug)
            except (SkillValidationError, SkillNotFoundError, SkillDisabledError) as exc:
                return json.dumps({"ok": False, "error": str(exc)})
            res_list = list(detail.summary.resources or detail.summary.references)
            return json.dumps(
                {
                    "ok": True,
                    "slug": detail.summary.slug,
                    "name": detail.summary.name,
                    "source": detail.summary.source,
                    "description": detail.summary.description,
                    "instructions": detail.body,
                    "references": list(detail.summary.references),
                    "resources": res_list,
                }
            )
        if canonical_name == "skills.read_resource":
            slug = str(arguments.get("slug", "")).strip()
            rel_path = str(arguments.get("path", "")).strip()
            try:
                view = self._resolve_session_workspace_context(
                    session_id,
                    workspace_trusted_override=workspace_trusted_override,
                )
                res = view.read_resource(slug, rel_path)
            except (SkillValidationError, SkillNotFoundError, SkillDisabledError) as exc:
                return json.dumps({"ok": False, "error": str(exc)})
            return json.dumps(res)
        if canonical_name == "data.list":
            category = arguments.get("category")
            query = arguments.get("query")
            raw_limit = arguments.get("limit", 50)
            limit = (
                int(raw_limit)
                if isinstance(raw_limit, int) and not isinstance(raw_limit, bool)
                else 50
            )
            files, counts, total, total_bytes = await self.data_vault.list_files(
                category=str(category) if isinstance(category, str) else None,
                query=str(query) if isinstance(query, str) else None,
                limit=max(1, min(200, limit)),
            )
            return json.dumps(
                {
                    "ok": True,
                    "data_dir": self.data_vault.display_data_dir(),
                    "total": total,
                    "total_bytes": total_bytes,
                    "counts_by_category": counts,
                    "files": [
                        {
                            "rel_path": f.rel_path,
                            "category": f.category,
                            "file_type": f.file_type,
                            "is_image": f.is_image,
                            "size_bytes": f.size_bytes,
                            "chunk_count": f.chunk_count,
                            "parse_error": f.parse_error,
                        }
                        for f in files
                    ],
                }
            )
        if canonical_name == "data.search":
            query = str(arguments.get("query", "")).strip()
            category = arguments.get("category")
            raw_limit = arguments.get("limit", 6)
            limit = (
                int(raw_limit)
                if isinstance(raw_limit, int) and not isinstance(raw_limit, bool)
                else 6
            )
            hits, mode = await self.data_vault.search(
                query,
                category=str(category) if isinstance(category, str) else None,
                limit=max(1, min(20, limit)),
            )
            return json.dumps(
                {
                    "ok": True,
                    "query": query,
                    "retrieval_mode": mode,
                    "count": len(hits),
                    "hits": [
                        {
                            "rel_path": h.rel_path,
                            "category": h.category,
                            "file_type": h.file_type,
                            "is_image": h.is_image,
                            "chunk_index": h.chunk_index,
                            "snippet": h.snippet,
                            "score": h.score,
                            "retrieval_mode": h.retrieval_mode,
                        }
                        for h in hits
                    ],
                }
            )
        if canonical_name == "data.read":
            rel_path = str(arguments.get("rel_path", "")).strip()
            raw_offset = arguments.get("offset", 0)
            offset = (
                int(raw_offset)
                if isinstance(raw_offset, int) and not isinstance(raw_offset, bool)
                else 0
            )
            raw_max = arguments.get("max_chars", 12000)
            max_chars = (
                int(raw_max)
                if isinstance(raw_max, int) and not isinstance(raw_max, bool)
                else 12000
            )
            try:
                res = await self.data_vault.read_file(
                    rel_path,
                    offset=offset,
                    max_chars=max_chars,
                )
            except (DataVaultValidationError, DataVaultNotFoundError) as exc:
                return json.dumps({"ok": False, "error": str(exc)})
            return json.dumps(res)
        if canonical_name == "cloud.consult":
            task = str(arguments.get("task") or "")
            raw_context = arguments.get("context")
            context = str(raw_context) if isinstance(raw_context, str) else None
            raw_pool = arguments.get("prefer_pool")
            prefer_pool = str(raw_pool).strip().lower() if isinstance(raw_pool, str) else None
            raw_max = arguments.get("max_tokens")
            max_tokens = (
                int(raw_max)
                if isinstance(raw_max, int) and not isinstance(raw_max, bool) and raw_max > 0
                else None
            )
            try:
                res = await self.cloud_router.consult(
                    task=task,
                    context=context,
                    prefer_pool=prefer_pool,  # type: ignore[arg-type]
                    max_tokens=max_tokens,
                    session_id=session_id,
                    prefer_web_llm=prefer_web_llm,
                    preferred_web_llm_site=preferred_web_llm_site,
                )
            except (CloudBudgetExceededError, CloudUnavailableError, ValueError) as exc:
                return json.dumps(
                    {
                        "ok": False,
                        "error": str(exc),
                        "budget_exceeded": isinstance(exc, CloudBudgetExceededError),
                    }
                )
            return json.dumps(res)
        if canonical_name == "cloud.status":
            return json.dumps({"ok": True, **self.cloud_router.get_status_report()})
        output = await self.mcp_hub.call_tool(canonical_name, arguments)
        if self._should_wrap_untrusted_mcp_output(canonical_name):
            server_id, tool_name = canonical_name.split(".", 1)
            output = wrap_untrusted_external_content(
                source=f"custom_mcp:{server_id}",
                content=output,
                item_ref=tool_name,
            )
        return output

    def _schedule_episodic_summary(self, session_id: str, user_profile: dict[str, Any]) -> None:
        if not self.enable_auto_summarize:
            return
        if not user_profile.get("memory_enabled", True) or not user_profile.get(
            "auto_episodic_summary", True
        ):
            return
        if session_id in self._summarizing_sessions:
            return
        conv_msgs = [
            m
            for m in self.db.get_messages(session_id)
            if m.role in ("user", "assistant") and m.content.strip()
        ]
        if len(conv_msgs) < 4:
            return

        async def _run_summary() -> None:
            try:
                await self.memory_manager.summarize_session(session_id)
            except Exception as exc:  # pragma: no cover - background best-effort
                logger.warning("Background episodic summary failed for %s: %s", session_id, exc)
            finally:
                self._summarizing_sessions.discard(session_id)

        self._summarizing_sessions.add(session_id)
        try:
            task = asyncio.create_task(_run_summary())
            self._background_tasks.add(task)
            task.add_done_callback(self._background_tasks.discard)
        except RuntimeError:
            self._summarizing_sessions.discard(session_id)

    async def _call_chat_completion(
        self,
        profile: ModelProfile,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None,
        reasoning_effort: str | None,
        session_id: str | None = None,
        on_delta: Callable[[str, str], Awaitable[None]] | None = None,
    ) -> LLMResponse:
        messages = sanitize_messages_tool_calls(messages)
        if is_cloud_model_id(profile.model):
            cloud_params = inspect.signature(self.cloud_router.chat_completion).parameters
            cloud_kwargs: dict[str, Any] = {
                "tools": tools,
                "session_id": session_id,
            }
            if "reasoning_effort" in cloud_params:
                cloud_kwargs["reasoning_effort"] = reasoning_effort
            if "on_delta" in cloud_params and on_delta is not None:
                cloud_kwargs["on_delta"] = on_delta
            return await self.cloud_router.chat_completion(
                profile.model,
                messages,
                **cloud_kwargs,
            )
        sig = inspect.signature(self.llm_client.chat_completion)
        local_kwargs: dict[str, Any] = {"tools": tools}
        if "reasoning_effort" in sig.parameters:
            local_kwargs["reasoning_effort"] = reasoning_effort
        if "on_delta" in sig.parameters and on_delta is not None:
            local_kwargs["on_delta"] = on_delta
        return await self.llm_client.chat_completion(
            profile,
            messages,
            **local_kwargs,
        )

    def _resolve_and_encode_vision_attachment(self, raw_path: str) -> str:
        """Validate a user-attached image path against policy/MIME/magic-bytes and base64-encode."""
        evaluation = self.policy.evaluate("vision.inspect_image", {"path": raw_path})
        if evaluation.decision is PolicyDecision.DENY:
            raise ValueError(evaluation.reason)

        resolved = resolve_vision_image_path(
            raw_path,
            home_dir=self.policy._home_dir,
            repo_root=self.policy._repo_root,
        )
        uploads_root = (
            self.config.uploads_dir
            if self.config.uploads_dir.is_absolute()
            else (self.policy._repo_root / self.config.uploads_dir)
        ).resolve(strict=False)
        ws_att_repo_root = (
            self.policy._repo_root / "runtime" / "workspace" / "attachments"
        ).resolve(strict=False)
        ws_att_db_root = (self.config.db_path.parent / "workspace" / "attachments").resolve(
            strict=False
        )
        pictures_root = (self.policy._home_dir / "Pictures").resolve(strict=False)

        in_uploads = resolved.is_relative_to(uploads_root) and resolved != uploads_root
        in_ws_attachments = (
            resolved.is_relative_to(ws_att_repo_root) and resolved != ws_att_repo_root
        ) or (resolved.is_relative_to(ws_att_db_root) and resolved != ws_att_db_root)
        in_pictures = resolved.is_relative_to(pictures_root) and resolved != pictures_root
        if evaluation.decision is not PolicyDecision.AUTO_ALLOW and not (
            in_uploads or in_ws_attachments or in_pictures
        ):
            raise ValueError(
                f"Attached image path {raw_path!r} is outside allowed image directories "
                "(runtime/uploads, runtime/screenshots, ~/Documents, ~/Downloads, "
                "~/Desktop, ~/Pictures)."
            )
        if resolved.name.startswith("."):
            raise ValueError("Hidden dotfile image attachments are not permitted.")

        suffix = resolved.suffix.lower()
        mime_type = SUPPORTED_IMAGE_MIME_TYPES.get(suffix)
        if mime_type is None:
            raise ValueError(f"Unsupported image extension {resolved.suffix!r}")
        if not resolved.exists() or not resolved.is_file():
            raise FileNotFoundError(f"Attached image file not found: {raw_path}")

        size_bytes = resolved.stat().st_size
        if size_bytes <= 0 or size_bytes > MAX_IMAGE_BYTES:
            raise ValueError(f"Attached image size out of bounds (1..{MAX_IMAGE_BYTES} bytes)")

        raw = resolved.read_bytes()
        if not verify_image_magic_bytes(raw, mime_type):
            raise ValueError(f"Image magic bytes do not match declared type {mime_type}")
        b64 = base64.b64encode(raw).decode("ascii")
        return f"data:{mime_type};base64,{b64}"

    async def run_turn(
        self,
        session_id: str,
        user_content: str,
        *,
        model_profile: str | None = None,
        reasoning_effort: ThinkingLevel | None = None,
        mode: Literal["solo", "orchestrator"] | None = None,
        attachments: list[str] | None = None,
        active_skills: list[str] | None = None,
        connectors: list[str] | None = None,
        workspace_trusted: bool | None = None,
        automation_approval_policy: Literal[
            "read_only_safe", "pause_and_notify", "scoped_workspace_auto_apply"
        ]
        | None = None,
        on_event: EventCallback | None = None,
        skip_user_message_append: bool = False,
    ) -> TurnResult:
        """Run a policy-gated bounded ReAct turn for a user message."""
        session = self._get_session(session_id)
        effective_mode: Literal["solo", "orchestrator"]
        raw_mode = mode
        if raw_mode == "individual":  # type: ignore[comparison-overlap]
            effective_mode = "solo"
        elif raw_mode in {"solo", "orchestrator"}:
            effective_mode = raw_mode
        elif getattr(session, "mode", None) in {"solo", "orchestrator"}:
            effective_mode = session.mode  # type: ignore[assignment]
        else:
            default_exec = self.orchestrator_policy_store.get().default_execution_mode
            effective_mode = "orchestrator" if default_exec == "orchestrator" else "solo"
        profile_name = model_profile or session.model_profile
        user_profile = self.db.get_user_profile()
        user_default_effort = user_profile.get("default_reasoning_effort")
        raw_session_effort = getattr(session, "reasoning_effort", None)
        requested_effort: ThinkingLevel | None = (
            reasoning_effort
            if reasoning_effort is not None
            else (
                raw_session_effort  # type: ignore[assignment]
                if raw_session_effort in {"low", "medium", "high", "xhigh"}
                else None
            )
        )
        profile, resolved_effort = self.resolve_model_profile(
            profile_name,
            requested_effort,
            user_default_reasoning_effort=user_default_effort,
        )

        # Intercept on-demand /compact [focus] command without wasting a normal chat turn
        stripped_input = user_content.strip()
        if stripped_input == "/compact" or stripped_input.startswith("/compact "):
            focus_hint = stripped_input[len("/compact") :].strip() or None
            outcome = await self.compact_session_now(
                session_id,
                focus=focus_hint,
                trigger="manual",
                model_profile=profile_name,
                reasoning_effort=resolved_effort,
                on_event=on_event,
            )
            return TurnResult(
                session_id=session_id,
                status="completed",
                assistant_message=None,
                tool_events=(),
                pending_approvals=(),
                tool_trace=(),
                compaction=outcome,
            )

        if stripped_input == "/browser" or stripped_input.startswith("/browser "):
            browser_task = stripped_input[len("/browser") :].strip()
            if not skip_user_message_append:
                user_msg = self.db.add_message(session_id, "user", user_content)
                parent_msg_id = user_msg.id
            else:
                parent_msg_id = None
            return await self._run_solo_browser_turn(
                session_id=session_id,
                browser_task=browser_task,
                parent_turn_user_message_id=parent_msg_id,
                profile=profile,
                profile_name=profile_name,
                resolved_effort=resolved_effort,
                user_profile=user_profile,
                connector_warnings=[],
                on_event=on_event,
            )

        # Auto-compact before the user turn if context fill >= threshold (75% thinking / 80% std)
        pre_usage, _ = self.get_session_context(
            session_id,
            model_profile=profile_name,
            reasoning_effort=resolved_effort,
        )
        if pre_usage.fill_ratio >= pre_usage.auto_compact_threshold:
            try:
                await self.compact_session_now(
                    session_id,
                    trigger="auto",
                    model_profile=profile_name,
                    reasoning_effort=resolved_effort,
                    on_event=on_event,
                )
            except Exception as exc:  # pragma: no cover - graceful fallback to Stage A pruning
                logger.warning(
                    "Auto-compaction failed for session %s; continuing with pruned history: %s",
                    session_id,
                    exc,
                )

        clean_attachments = [
            a.strip() for a in (attachments or []) if isinstance(a, str) and a.strip()
        ][:4]

        prefer_web_llm, preferred_web_llm_site, remaining_connectors, web_llm_items = (
            _parse_web_llm_mentions(user_content, connectors)
        )
        prefer_browser = _has_browser_mention(user_content, remaining_connectors)
        non_browser_connectors = [
            c for c in remaining_connectors if str(c).strip().lstrip("@").lower() != "browser"
        ]
        remaining_connectors_for_turn = remaining_connectors

        turn_connectors_context = ""
        connector_warnings: list[str] = []
        priority_mcp_servers: list[str] = []
        preloaded_connector_namespaces: list[str] = []
        resolved_items_all: list[dict[str, Any]] = list(web_llm_items)
        ctx_parts: list[str] = []
        if remaining_connectors_for_turn:
            resolved_connectors = await self.connector_registry.resolve_connectors(
                session_id,
                remaining_connectors_for_turn,
                supports_vision=profile.supports_vision,
            )
            connector_warnings = list(resolved_connectors.warnings)
            priority_mcp_servers = list(getattr(resolved_connectors, "priority_mcp_servers", ()))
            preloaded_connector_namespaces = list(
                getattr(resolved_connectors, "preloaded_namespaces", ())
            )
            for extra_img in resolved_connectors.extra_image_attachments:
                if extra_img not in clean_attachments and len(clean_attachments) < 4:
                    clean_attachments.append(extra_img)
            ctx_parts.extend(resolved_connectors.context_blocks)
            resolved_items_all.extend(resolved_connectors.resolved_items)
            if connector_warnings:
                ctx_parts.append(
                    "[Connector Warnings]\n" + "\n".join(f"- {w}" for w in connector_warnings)
                )
        if prefer_web_llm:
            ctx_parts.append(
                format_web_llm_priority_hint(
                    effective_mode,
                    preferred_site=preferred_web_llm_site,
                )
            )
            if "cloud" not in preloaded_connector_namespaces:
                preloaded_connector_namespaces.append("cloud")
        turn_connectors_context = "\n\n".join(ctx_parts)
        if resolved_items_all or connector_warnings:
            await _emit(
                on_event,
                "connectors_resolved",
                {
                    "session_id": session_id,
                    "resolved": resolved_items_all,
                    "warnings": connector_warnings,
                },
            )

        parent_turn_user_message_id: str | None = None
        if not skip_user_message_append:
            user_msg = self.db.add_message(
                session_id,
                "user",
                user_content,
                attachments=clean_attachments or None,
            )
            parent_turn_user_message_id = user_msg.id
        else:
            existing_msgs = self.db.get_messages(session_id)
            for m in reversed(existing_msgs):
                if m.role == "user":
                    parent_turn_user_message_id = m.id
                    if not clean_attachments and m.attachments_json:
                        try:
                            parsed_atts = json.loads(m.attachments_json)
                            if isinstance(parsed_atts, list):
                                clean_attachments = [
                                    str(a).strip()
                                    for a in parsed_atts
                                    if isinstance(a, str) and a.strip()
                                ][:4]
                        except ValueError:
                            pass
                    break
        await _emit(
            on_event,
            "turn_started",
            {
                "session_id": session_id,
                "model_profile": profile_name,
                "reasoning_effort": resolved_effort,
                "mode": effective_mode,
            },
        )

        multimodal_uris: list[str] = []
        if profile.supports_vision and clean_attachments:
            extra_secrets = self.memory_manager._extra_secrets()
            for raw_path in clean_attachments:
                t_att = time.perf_counter()
                att_target = extract_target_resource(
                    "vision.direct_attachment",
                    {"path": raw_path},
                    extra_secrets=extra_secrets,
                )
                try:
                    uri = self._resolve_and_encode_vision_attachment(raw_path)
                    att_ms = int((time.perf_counter() - t_att) * 1000)
                    multimodal_uris.append(uri)
                    self.db.record_audit_event(
                        session_id=session_id,
                        tool_name="vision.direct_attachment",
                        arguments={"path": raw_path},
                        policy_tier="tier_0_read_only",
                        decision="auto_allow",
                        approval_status="auto_allowed",
                        duration_ms=att_ms,
                        event_scope="agent_chat",
                        action_type="read",
                        target_resource=att_target,
                        model_profile=profile_name,
                    )
                except (ValueError, FileNotFoundError) as exc:
                    att_ms = int((time.perf_counter() - t_att) * 1000)
                    err_text = f"Image attachment rejected: {exc}"
                    self.db.record_audit_event(
                        session_id=session_id,
                        tool_name="vision.direct_attachment",
                        arguments={"path": raw_path},
                        policy_tier="tier_0_read_only",
                        decision="deny",
                        approval_status="denied",
                        error_text=err_text,
                        duration_ms=att_ms,
                        event_scope="agent_chat",
                        action_type="read",
                        target_resource=att_target,
                        model_profile=profile_name,
                    )
                    err_msg = self.db.add_message(session_id, "assistant", err_text)
                    await _emit(
                        on_event,
                        "assistant_message",
                        {
                            "session_id": session_id,
                            "message_id": err_msg.id,
                            "content": err_msg.content,
                            "reasoning_content": None,
                            "tool_trace": [],
                        },
                    )
                    return TurnResult(
                        session_id=session_id,
                        status="completed",
                        assistant_message=err_msg,
                        tool_events=(),
                        pending_approvals=(),
                        tool_trace=(),
                    )

        known_tokens = self._known_connector_tokens()
        has_other_for_browser = bool(non_browser_connectors) or _has_other_connector_mentions(
            user_content,
            known_servers=known_tokens - {"browser"},
            ignored_tokens=("browser",),
        )
        has_other_for_web_llm = bool(remaining_connectors) or _has_other_connector_mentions(
            user_content,
            known_servers=known_tokens,
            ignored_tokens=("web_llm",),
        )
        if (
            effective_mode == "solo"
            and prefer_browser
            and not prefer_web_llm
            and not has_other_for_browser
            and not clean_attachments
            and not (
                isinstance(self.mcp_hub.list_connected_servers(), dict)
                and "browser" in self.mcp_hub.list_connected_servers()
            )
        ):
            return await self._run_solo_browser_turn(
                session_id=session_id,
                browser_task=_clean_browser_prompt(user_content),
                parent_turn_user_message_id=parent_turn_user_message_id,
                profile=profile,
                profile_name=profile_name,
                resolved_effort=resolved_effort,
                user_profile=user_profile,
                connector_warnings=connector_warnings,
                on_event=on_event,
            )
        if (
            effective_mode == "solo"
            and prefer_web_llm
            and not has_other_for_web_llm
            and not prefer_browser
            and not clean_attachments
        ):
            return await self._run_solo_web_llm_turn(
                session_id=session_id,
                user_content=user_content,
                parent_turn_user_message_id=parent_turn_user_message_id,
                profile_name=profile_name,
                user_profile=user_profile,
                preferred_web_llm_site=preferred_web_llm_site,
                connector_warnings=connector_warnings,
                on_event=on_event,
            )

        await self._persist_last_model_id(session_id, profile_name)
        active_namespaces: set[str] = set(BASE_TOOL_NAMESPACES)
        if effective_mode == "orchestrator" and profile.supports_tools:
            active_namespaces.add("subagent")
        if clean_attachments:
            active_namespaces.add("vision")
        for ns in preloaded_connector_namespaces:
            if isinstance(ns, str) and ns.strip():
                active_namespaces.add(ns.strip())
        if profile.supports_tools and self._should_auto_activate_coding(session, session_id):
            _, init_by_ns = self._discover_catalog_tools(
                allow_subagent_delegate=effective_mode == "orchestrator"
            )
            if "coding" in init_by_ns:
                active_namespaces.add("coding")
        turn_pinned_namespaces: set[str] = {
            ns.strip()
            for ns in (*priority_mcp_servers, *preloaded_connector_namespaces)
            if isinstance(ns, str) and ns.strip() and ns.strip() not in ALWAYS_ON_NAMESPACES
        }
        active_ns_mru: list[str] = [
            ns for ns in sorted(active_namespaces) if ns not in ALWAYS_ON_NAMESPACES
        ]
        priority_connectors_block = (
            format_priority_connectors_block(priority_mcp_servers) if profile.supports_tools else ""
        )

        turn_memory_context = ""
        if user_profile.get("memory_enabled", True):
            try:
                turn_memory_context = await self.memory_manager.retrieve_turn_context(user_content)
            except Exception as exc:  # pragma: no cover - graceful degradation
                logger.warning("Turn memory retrieval failed: %s", exc)
        turn_merged_view = self._resolve_session_workspace_context(
            session_id,
            workspace_trusted_override=workspace_trusted,
        )
        turn_skills_context = self._build_active_skills_context(
            session,
            active_skills=active_skills,
            merged_view=turn_merged_view,
        )
        turn_workspace_context = self._build_workspace_context(
            session_id,
            supports_vision=profile.supports_vision,
        )
        tool_events: list[ToolEvent] = []
        tool_trace: list[dict[str, Any]] = []
        pending_approvals: list[ApprovalRecord] = []
        accumulated_reasoning: list[str] = []
        sanity_retries_by_tool: dict[str, int] = {}
        active_batch_calls: list[tuple[str, str]] = []
        responded_call_ids: set[str] = set()

        try:
            return await self._run_turn_loop(
                session_id=session_id,
                mode=effective_mode,
                parent_turn_user_message_id=parent_turn_user_message_id,
                profile=profile,
                profile_name=profile_name,
                resolved_effort=resolved_effort,
                session_reasoning_effort=requested_effort,
                user_profile=user_profile,
                clean_attachments=clean_attachments,
                multimodal_uris=multimodal_uris,
                active_namespaces=active_namespaces,
                active_ns_mru=active_ns_mru,
                pinned_namespaces=turn_pinned_namespaces,
                turn_memory_context=turn_memory_context,
                turn_skills_context=turn_skills_context,
                turn_workspace_context=turn_workspace_context,
                turn_connectors_context=turn_connectors_context,
                priority_connectors_block=priority_connectors_block,
                connector_warnings=connector_warnings,
                tool_events=tool_events,
                tool_trace=tool_trace,
                pending_approvals=pending_approvals,
                accumulated_reasoning=accumulated_reasoning,
                sanity_retries_by_tool=sanity_retries_by_tool,
                active_batch_calls=active_batch_calls,
                responded_call_ids=responded_call_ids,
                on_event=on_event,
                prefer_web_llm=prefer_web_llm,
                preferred_web_llm_site=preferred_web_llm_site,
                workspace_trusted_override=workspace_trusted,
                automation_approval_policy=automation_approval_policy,
            )
        except asyncio.CancelledError:
            for call_id, wire_name in active_batch_calls:
                if call_id not in responded_call_ids:
                    self._append_tool_message(
                        session_id,
                        tool_call_id=call_id,
                        wire_name=wire_name,
                        content=json.dumps({"ok": False, "error": "Cancelled by user"}),
                    )
                    responded_call_ids.add(call_id)
            raise

    def _known_connector_tokens(self) -> set[str]:
        tokens: set[str] = set()
        if self.mcp_hub is not None:
            for server_id in getattr(self.mcp_hub, "connected_servers", lambda: ())():
                if isinstance(server_id, str) and server_id.strip():
                    tokens.add(server_id.strip().lower())
        return tokens

    def _build_browser_pause_payload(
        self,
        *,
        canonical_name: str,
        pause_exc: _BrowserPauseRequired | _BrowserDirectDomainPauseRequired,
        solo_browser_turn: bool = False,
    ) -> tuple[dict[str, Any], dict[str, Any], str]:
        if isinstance(pause_exc, _BrowserPauseRequired):
            pending = pause_exc.result.pending_approval
            assert pending is not None
            payload_preview: dict[str, Any] = {
                "kind": pending.kind,
                "domain": pending.domain,
                "url": pending.url,
                "allowed_decisions": list(pending.allowed_decisions),
                "reason": pending.reason,
                "browser_run_id": pause_exc.state.run_id,
                "action": pending.tool_name,
                "arguments": pending.arguments,
                "solo_browser_turn": solo_browser_turn,
            }
            if pending.guardrail_key:
                payload_preview["guardrail_key"] = pending.guardrail_key
            exec_args: dict[str, Any] = {
                "browser_run_id": pause_exc.state.run_id,
                "kind": pending.kind,
                "domain": pending.domain,
                "url": pending.url,
                "action": pending.tool_name,
                "arguments": pending.arguments,
            }
        else:
            payload_preview = {
                "kind": "browser_domain",
                "domain": pause_exc.exc.domain,
                "url": pause_exc.exc.url,
                "allowed_decisions": ["allow_once", "always_allow", "block"],
                "reason": pause_exc.exc.reason,
                "browser_run_id": None,
                "solo_browser_turn": False,
            }
            exec_args = dict(pause_exc.arguments)

        preview_doc = {
            "ok": True,
            "dry_run": True,
            "external_preview": True,
            "tool_name": canonical_name,
            **payload_preview,
        }
        return payload_preview, exec_args, json.dumps(preview_doc, indent=2)

    async def _run_solo_browser_turn(
        self,
        *,
        session_id: str,
        browser_task: str,
        parent_turn_user_message_id: str | None,
        profile: ModelProfile,
        profile_name: str,
        resolved_effort: str | None,
        user_profile: dict[str, Any],
        connector_warnings: list[str],
        on_event: EventCallback | None,
    ) -> TurnResult:
        """Deterministically execute BrowserSubagent for /browser or solo @browser turns."""
        del parent_turn_user_message_id, resolved_effort
        cleaned_task = browser_task.strip()
        if not cleaned_task:
            msg_text = (
                "Provide a browser task, e.g. "
                "`/browser Open https://docs.python.org and summarize asyncio.TaskGroup`."
            )
            assistant_msg = self.db.add_message(session_id, "assistant", msg_text)
            await _emit(
                on_event,
                "assistant_message",
                {
                    "session_id": session_id,
                    "message_id": assistant_msg.id,
                    "content": assistant_msg.content,
                    "reasoning_content": None,
                    "tool_trace": [],
                },
            )
            return TurnResult(
                session_id=session_id,
                status="completed",
                assistant_message=assistant_msg,
                tool_events=(),
                pending_approvals=(),
                tool_trace=(),
                connector_warnings=tuple(connector_warnings),
            )

        canonical_name = "browser.run_task"
        wire_name = canonical_to_wire_name(canonical_name)
        call_id = f"call_browser_{uuid.uuid4().hex[:12]}"
        exec_args: dict[str, Any] = {"task": cleaned_task}
        extra_secrets = self.memory_manager._extra_secrets()
        safe_args = _redact_audit_value(exec_args, extra_secrets)

        await _emit(
            on_event,
            "tool_call_started",
            {
                "session_id": session_id,
                "call_id": call_id,
                "tool_name": canonical_name,
                "arguments": safe_args,
            },
        )

        evaluation = self._evaluate_policy(canonical_name, exec_args)
        tier_label = evaluation.tier.value if evaluation.tier is not None else "tier_0_read_only"
        _, activity_action = classify_activity(
            "tool_call",
            canonical_name,
            tier_label,
            session_id=session_id,
        )
        target_res = extract_target_resource(
            canonical_name,
            exec_args,
            extra_secrets=extra_secrets,
        )
        if evaluation.decision is PolicyDecision.DENY:
            safe_reason = redact_secrets(evaluation.reason, extra_secrets=extra_secrets)
            audit = self.db.record_audit_event(
                session_id=session_id,
                tool_name=canonical_name,
                arguments=safe_args,
                policy_tier=tier_label,
                decision=PolicyDecision.DENY.value,
                approval_status="denied",
                error_text=safe_reason,
                event_scope="agent_chat",
                action_type=activity_action,
                target_resource=target_res,
                model_profile=profile_name,
            )
            assistant_msg = self.db.add_message(
                session_id,
                "assistant",
                f"Browser request blocked by policy: {safe_reason}",
            )
            event = ToolEvent(
                audit_id=audit.id,
                tool_name=canonical_name,
                policy_tier=tier_label,
                decision=PolicyDecision.DENY.value,
                approval_status="denied",
                error_text=safe_reason,
            )
            await _emit(
                on_event,
                "assistant_message",
                {
                    "session_id": session_id,
                    "message_id": assistant_msg.id,
                    "content": assistant_msg.content,
                    "reasoning_content": None,
                    "tool_trace": [],
                },
            )
            return TurnResult(
                session_id=session_id,
                status="completed",
                assistant_message=assistant_msg,
                tool_events=(event,),
                pending_approvals=(),
                tool_trace=(),
                connector_warnings=tuple(connector_warnings),
            )

        audit = self.db.record_audit_event(
            session_id=session_id,
            tool_name=canonical_name,
            arguments=safe_args,
            policy_tier=tier_label,
            decision=evaluation.decision.value,
            approval_status="auto_allowed",
            event_scope="agent_chat",
            action_type=activity_action,
            target_resource=target_res,
            model_profile=profile_name,
        )

        self.db.add_message(
            session_id,
            "assistant",
            "",
            tool_calls=[
                {
                    "id": call_id,
                    "type": "function",
                    "function": {
                        "name": wire_name,
                        "arguments": json.dumps(exec_args),
                    },
                }
            ],
        )

        async def _forward_step(step_payload: dict[str, Any]) -> None:
            await _emit(on_event, "browser_subagent_step", step_payload)

        t0 = time.perf_counter()
        try:
            state, res = await self.browser_service.start_subagent_task(
                cleaned_task,
                session_id=session_id,
                profile=profile,
                on_step=_forward_step if on_event is not None else None,
            )
        except Exception as exc:
            elapsed_ms = int((time.perf_counter() - t0) * 1000)
            err_text = redact_secrets(str(exc), extra_secrets=extra_secrets)
            tool_output = json.dumps({"ok": False, "error": err_text})
            self.db.update_audit_result(audit.id, error_text=err_text, duration_ms=elapsed_ms)
            self._append_tool_message(
                session_id, tool_call_id=call_id, wire_name=wire_name, content=tool_output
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
                "call_id": call_id,
                "tool_name": canonical_name,
                "arguments": safe_args,
                "output": _truncate_summary(err_text),
                "tier": tier_label,
                "decision": evaluation.decision.value,
                "duration_ms": elapsed_ms,
                "status": "error",
            }
            await _emit(on_event, "tool_call_finished", {"session_id": session_id, **trace_entry})
            await _emit(on_event, "tool_event", asdict(event))
            assistant_msg = self.db.add_message(
                session_id, "assistant", err_text, tool_trace=[trace_entry]
            )
            await _emit(
                on_event,
                "assistant_message",
                {
                    "session_id": session_id,
                    "message_id": assistant_msg.id,
                    "content": assistant_msg.content,
                    "reasoning_content": None,
                    "tool_trace": [trace_entry],
                },
            )
            return TurnResult(
                session_id=session_id,
                status="completed",
                assistant_message=assistant_msg,
                tool_events=(event,),
                pending_approvals=(),
                tool_trace=(trace_entry,),
                connector_warnings=tuple(connector_warnings),
            )

        elapsed_ms = int((time.perf_counter() - t0) * 1000)
        if res.status == "awaiting_approval" and res.pending_approval is not None:
            pause_exc = _BrowserPauseRequired(state=state, result=res)
            payload_preview, ap_args, dry_run_preview = self._build_browser_pause_payload(
                canonical_name=canonical_name,
                pause_exc=pause_exc,
                solo_browser_turn=True,
            )
            ap_audit = self.db.record_audit_event(
                session_id=session_id,
                tool_name=canonical_name,
                arguments=_redact_audit_value(ap_args, extra_secrets),
                policy_tier=PolicyTier.TIER_1_LOCAL_WRITE.value,
                decision=PolicyDecision.REQUIRE_APPROVAL.value,
                dry_run_preview=dry_run_preview,
                approval_status=ApprovalStatus.PENDING.value,
                event_scope="agent_chat",
                action_type="local_write",
                target_resource=res.pending_approval.domain
                or res.pending_approval.url
                or target_res,
                model_profile=profile_name,
            )
            approval = self.db.create_approval(
                audit_id=ap_audit.id,
                session_id=session_id,
                tool_name=canonical_name,
                arguments=ap_args,
                policy_tier=PolicyTier.TIER_1_LOCAL_WRITE.value,
                dry_run_preview=dry_run_preview,
                payload_preview=payload_preview,
                requires_send_pin=False,
            )
            self._append_tool_message(
                session_id,
                tool_call_id=call_id,
                wire_name=wire_name,
                content=json.dumps(
                    {
                        "ok": True,
                        "status": "awaiting_approval",
                        "approval_id": approval.id,
                        **payload_preview,
                    }
                ),
            )
            event = ToolEvent(
                audit_id=ap_audit.id,
                tool_name=canonical_name,
                policy_tier=PolicyTier.TIER_1_LOCAL_WRITE.value,
                decision=PolicyDecision.REQUIRE_APPROVAL.value,
                approval_status=ApprovalStatus.PENDING.value,
                result_summary=_truncate_summary(dry_run_preview),
                duration_ms=elapsed_ms,
            )
            trace_entry = {
                "call_id": call_id,
                "tool_name": canonical_name,
                "arguments": safe_args,
                "output": _truncate_summary(dry_run_preview),
                "tier": PolicyTier.TIER_1_LOCAL_WRITE.value,
                "decision": PolicyDecision.REQUIRE_APPROVAL.value,
                "duration_ms": elapsed_ms,
                "status": "awaiting_approval",
            }
            await _emit(on_event, "tool_call_finished", {"session_id": session_id, **trace_entry})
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
                    "payload_sha256": approval.payload_sha256,
                    "payload_preview": payload_preview,
                    "requires_send_pin": False,
                },
            )
            return TurnResult(
                session_id=session_id,
                status="awaiting_approval",
                assistant_message=None,
                tool_events=(event,),
                pending_approvals=(approval,),
                tool_trace=(trace_entry,),
                connector_warnings=tuple(connector_warnings),
            )

        tool_output = redact_secrets(
            json.dumps(
                {
                    "ok": res.status in {"completed", "checkpoint_reached", "takeover_requested"},
                    "status": res.status,
                    "run_id": res.run_id,
                    "steps_completed": res.steps_completed,
                    "step_limit": res.step_limit,
                    "current_url": res.current_url,
                    "summary": res.summary,
                    "error": res.error,
                }
            ),
            extra_secrets=extra_secrets,
        )
        summary = _truncate_summary(tool_output)
        self.db.update_audit_result(
            audit.id,
            result_summary=summary,
            error_text=res.error,
            duration_ms=elapsed_ms,
        )
        self._append_tool_message(
            session_id, tool_call_id=call_id, wire_name=wire_name, content=tool_output
        )
        event = ToolEvent(
            audit_id=audit.id,
            tool_name=canonical_name,
            policy_tier=tier_label,
            decision=evaluation.decision.value,
            approval_status="auto_allowed",
            result_summary=summary,
            error_text=res.error,
            duration_ms=elapsed_ms,
        )
        trace_entry = {
            "call_id": call_id,
            "tool_name": canonical_name,
            "arguments": safe_args,
            "output": summary,
            "tier": tier_label,
            "decision": evaluation.decision.value,
            "duration_ms": elapsed_ms,
            "status": "completed"
            if res.status in {"completed", "checkpoint_reached", "takeover_requested"}
            else "error",
        }
        await _emit(on_event, "tool_call_finished", {"session_id": session_id, **trace_entry})
        await _emit(on_event, "tool_event", asdict(event))

        final_text = redact_secrets(res.summary or "", extra_secrets=extra_secrets)
        await _emit(on_event, "content_chunk", {"session_id": session_id, "text": final_text})
        assistant_msg = self.db.add_message(
            session_id,
            "assistant",
            final_text,
            reasoning_content=None,
            tool_trace=[trace_entry],
        )
        await _emit(
            on_event,
            "assistant_message",
            {
                "session_id": session_id,
                "message_id": assistant_msg.id,
                "content": assistant_msg.content,
                "reasoning_content": None,
                "tool_trace": [trace_entry],
                "connector_warnings": connector_warnings,
            },
        )
        self._schedule_episodic_summary(session_id, user_profile)
        return TurnResult(
            session_id=session_id,
            status="completed",
            assistant_message=assistant_msg,
            tool_events=(event,),
            pending_approvals=(),
            tool_trace=(trace_entry,),
            connector_warnings=tuple(connector_warnings),
        )

    async def _run_solo_web_llm_turn(
        self,
        *,
        session_id: str,
        user_content: str,
        parent_turn_user_message_id: str | None,
        profile_name: str,
        user_profile: dict[str, Any],
        preferred_web_llm_site: WebLlmSiteId | None,
        connector_warnings: list[str],
        on_event: EventCallback | None,
    ) -> TurnResult:
        """Deterministically execute cloud.consult for Solo-mode @web_llm turns."""
        resolved_web_model_id = (
            f"web_llm:{preferred_web_llm_site}" if preferred_web_llm_site else "web_llm"
        )
        await self._persist_last_model_id(session_id, resolved_web_model_id)

        cleaned_task = _clean_web_llm_prompt(user_content)
        conv_context = _format_web_llm_followup_context(
            self.db.get_messages(session_id),
            exclude_message_id=parent_turn_user_message_id,
        )
        canonical_name = "cloud.consult"
        wire_name = canonical_to_wire_name(canonical_name)
        call_id = f"call_web_llm_{uuid.uuid4().hex[:12]}"

        exec_args: dict[str, Any] = {"task": cleaned_task}
        if conv_context:
            exec_args["context"] = conv_context

        trace_display_args: dict[str, Any] = {
            **exec_args,
            "prefer_web_llm": True,
        }
        if preferred_web_llm_site is not None:
            trace_display_args["preferred_web_llm_site"] = preferred_web_llm_site

        extra_secrets = self.memory_manager._extra_secrets()
        safe_args = _redact_audit_value(trace_display_args, extra_secrets)
        await _emit(
            on_event,
            "tool_call_started",
            {
                "session_id": session_id,
                "call_id": call_id,
                "tool_name": canonical_name,
                "arguments": safe_args,
            },
        )

        evaluation = self._evaluate_policy(canonical_name, exec_args)
        tier_label = evaluation.tier.value if evaluation.tier is not None else "tier_0_read_only"
        _, activity_action = classify_activity(
            "tool_call",
            canonical_name,
            tier_label,
            session_id=session_id,
        )
        target_res = extract_target_resource(
            canonical_name,
            exec_args,
            extra_secrets=extra_secrets,
        )
        audit = self.db.record_audit_event(
            session_id=session_id,
            tool_name=canonical_name,
            arguments=safe_args,
            policy_tier=tier_label,
            decision=evaluation.decision.value,
            approval_status="auto_allowed",
            event_scope="agent_chat",
            action_type=activity_action,
            target_resource=target_res,
            model_profile=profile_name,
        )

        self.db.add_message(
            session_id,
            "assistant",
            "",
            tool_calls=[
                {
                    "id": call_id,
                    "type": "function",
                    "function": {
                        "name": wire_name,
                        "arguments": json.dumps(exec_args),
                    },
                }
            ],
        )

        t0 = time.perf_counter()
        res_ok = False
        final_text = ""
        tool_output = ""
        try:
            raw_output = await self._execute_tool(
                canonical_name,
                exec_args,
                session_id=session_id,
                prefer_web_llm=True,
                preferred_web_llm_site=preferred_web_llm_site,
            )
            tool_output = redact_secrets(raw_output, extra_secrets=extra_secrets)
            elapsed_ms = int((time.perf_counter() - t0) * 1000)
            summary = _truncate_summary(tool_output)
            try:
                parsed = json.loads(tool_output)
            except ValueError:
                parsed = {}
            if isinstance(parsed, dict) and parsed.get("ok") is True:
                slug = parsed.get("model_slug")
                if isinstance(slug, str) and is_web_llm_model_id(slug) and slug != "web_llm":
                    resolved_web_model_id = slug
                    await self._persist_last_model_id(session_id, slug)
                content_str = str(parsed.get("content") or "").strip()
                if content_str:
                    res_ok = True
                    final_text = content_str
                else:
                    final_text = "Web-LLM returned an empty response."
            else:
                err_detail = (
                    str(parsed.get("error") or "").strip() if isinstance(parsed, dict) else ""
                )
                final_text = err_detail or "Web-LLM consultation failed."

            if res_ok:
                self.db.update_audit_result(
                    audit.id,
                    result_summary=summary,
                    duration_ms=elapsed_ms,
                )
            else:
                self.db.update_audit_result(
                    audit.id,
                    result_summary=summary,
                    error_text=redact_secrets(final_text, extra_secrets=extra_secrets),
                    duration_ms=elapsed_ms,
                )
            self._append_tool_message(
                session_id,
                tool_call_id=call_id,
                wire_name=wire_name,
                content=tool_output,
            )
            event = ToolEvent(
                audit_id=audit.id,
                tool_name=canonical_name,
                policy_tier=tier_label,
                decision=evaluation.decision.value,
                approval_status="auto_allowed",
                result_summary=summary if res_ok else None,
                error_text=None if res_ok else final_text,
                duration_ms=elapsed_ms,
            )
            trace_entry: dict[str, Any] = {
                "call_id": call_id,
                "tool_name": canonical_name,
                "arguments": safe_args,
                "output": summary,
                "tier": tier_label,
                "decision": evaluation.decision.value,
                "duration_ms": elapsed_ms,
                "status": "completed" if res_ok else "error",
            }
        except Exception as exc:
            elapsed_ms = int((time.perf_counter() - t0) * 1000)
            err_text = redact_secrets(str(exc), extra_secrets=extra_secrets)
            final_text = err_text
            tool_output = json.dumps({"ok": False, "error": err_text})
            self.db.update_audit_result(
                audit.id,
                error_text=err_text,
                duration_ms=elapsed_ms,
            )
            self._append_tool_message(
                session_id,
                tool_call_id=call_id,
                wire_name=wire_name,
                content=tool_output,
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
                "call_id": call_id,
                "tool_name": canonical_name,
                "arguments": safe_args,
                "output": _truncate_summary(err_text),
                "tier": tier_label,
                "decision": evaluation.decision.value,
                "duration_ms": elapsed_ms,
                "status": "error",
            }

        tool_events = [event]
        tool_trace = [trace_entry]
        await _emit(
            on_event,
            "tool_call_finished",
            {"session_id": session_id, **trace_entry},
        )
        await _emit(on_event, "tool_event", asdict(event))
        await _emit(
            on_event,
            "content_chunk",
            {"session_id": session_id, "text": final_text},
        )

        assistant_msg = self.db.add_message(
            session_id,
            "assistant",
            final_text,
            reasoning_content=None,
            tool_trace=tool_trace,
        )
        await _emit(
            on_event,
            "assistant_message",
            {
                "session_id": session_id,
                "message_id": assistant_msg.id,
                "content": assistant_msg.content,
                "reasoning_content": None,
                "tool_trace": tool_trace,
                "connector_warnings": connector_warnings,
            },
        )
        self._schedule_episodic_summary(session_id, user_profile)
        return TurnResult(
            session_id=session_id,
            status="completed",
            assistant_message=assistant_msg,
            tool_events=tuple(tool_events),
            pending_approvals=(),
            tool_trace=tuple(tool_trace),
            connector_warnings=tuple(connector_warnings),
            subagent_batches=(),
        )

    def _reconstruct_turn_active_namespaces(
        self,
        session_id: str,
        *,
        extra_tool_name: str | None = None,
        include_subagent: bool = False,
    ) -> set[str]:
        """Reconstruct active_namespaces for the current user turn before approval resume."""
        active: set[str] = set(BASE_TOOL_NAMESPACES)
        if include_subagent:
            active.add("subagent")
        _, catalog_by_namespace = self._discover_catalog_tools(
            allow_subagent_delegate=include_subagent
        )
        if self._should_auto_activate_coding(None, session_id) and "coding" in catalog_by_namespace:
            active.add("coding")

        msgs = self.db.get_messages(session_id)
        last_user_idx = 0
        for idx, msg in enumerate(msgs):
            if msg.role == "user":
                last_user_idx = idx
        turn_msgs = msgs[last_user_idx:]

        if turn_msgs and turn_msgs[0].role == "user" and turn_msgs[0].attachments_json:
            try:
                parsed_atts = json.loads(turn_msgs[0].attachments_json)
                if isinstance(parsed_atts, list) and any(
                    isinstance(a, str) and a.strip() for a in parsed_atts
                ):
                    active.add("vision")
            except ValueError:
                pass

        def _add_ns_from_tool_name(raw_name: str) -> None:
            cleaned = raw_name.strip()
            if not cleaned:
                return
            try:
                canon = wire_to_canonical_name(cleaned)
            except ValueError:
                canon = cleaned
            if "." in canon:
                ns = canon.split(".", 1)[0]
                if ns and ns != "tools":
                    active.add(ns)

        for msg in turn_msgs:
            if msg.role == "assistant" and msg.tool_calls_json:
                try:
                    tcs = json.loads(msg.tool_calls_json)
                except ValueError:
                    tcs = []
                if isinstance(tcs, list):
                    for tc in tcs:
                        if not isinstance(tc, Mapping):
                            continue
                        fn = tc.get("function")
                        if not isinstance(fn, Mapping):
                            continue
                        fn_name = str(fn.get("name") or "")
                        _add_ns_from_tool_name(fn_name)
                        try:
                            canon = wire_to_canonical_name(fn_name)
                        except ValueError:
                            canon = fn_name
                        if canon == "tools.activate":
                            try:
                                args = json.loads(str(fn.get("arguments") or "{}"))
                            except ValueError:
                                args = {}
                            if isinstance(args, Mapping):
                                raw_srvs = args.get("servers")
                                srv_list = (
                                    [raw_srvs]
                                    if isinstance(raw_srvs, str)
                                    else (raw_srvs if isinstance(raw_srvs, list) else [])
                                )
                                for raw_srv in srv_list:
                                    if not isinstance(raw_srv, str):
                                        continue
                                    tok = raw_srv.strip().lstrip("@").lower()
                                    if (
                                        tok == "web"
                                        and "web" not in catalog_by_namespace
                                        and "web_search" in catalog_by_namespace
                                    ):
                                        tok = "web_search"
                                    if tok in catalog_by_namespace and tok != "tools":
                                        active.add(tok)
            elif msg.role == "tool":
                if msg.tool_calls_json:
                    try:
                        meta = json.loads(msg.tool_calls_json)
                    except ValueError:
                        meta = {}
                    if isinstance(meta, Mapping) and isinstance(meta.get("name"), str):
                        _add_ns_from_tool_name(meta["name"])
                try:
                    payload = json.loads(msg.content)
                except ValueError:
                    payload = None
                if isinstance(payload, Mapping):
                    for key in ("activated", "already_active"):
                        vals = payload.get(key)
                        if isinstance(vals, list):
                            for ns in vals:
                                if isinstance(ns, str) and ns.strip() and ns.strip() != "tools":
                                    active.add(ns.strip())

        if extra_tool_name:
            _add_ns_from_tool_name(extra_tool_name)

        return active

    async def _run_turn_loop(
        self,
        *,
        session_id: str,
        mode: str = "solo",
        parent_turn_user_message_id: str | None = None,
        turn_batches: list[tuple[SubagentBatchRecord, tuple[SubagentRunRecord, ...]]] | None = None,
        profile: ModelProfile,
        profile_name: str,
        resolved_effort: str | None,
        session_reasoning_effort: str | None = None,
        user_profile: dict[str, Any],
        clean_attachments: list[str],
        multimodal_uris: list[str],
        active_namespaces: set[str],
        active_ns_mru: list[str] | None = None,
        pinned_namespaces: Iterable[str] = (),
        turn_memory_context: str,
        turn_skills_context: str,
        turn_workspace_context: str,
        turn_connectors_context: str,
        priority_connectors_block: str,
        connector_warnings: list[str],
        tool_events: list[ToolEvent],
        tool_trace: list[dict[str, Any]],
        pending_approvals: list[ApprovalRecord],
        accumulated_reasoning: list[str],
        sanity_retries_by_tool: dict[str, int],
        active_batch_calls: list[tuple[str, str]],
        responded_call_ids: set[str],
        on_event: EventCallback | None,
        ephemeral_step0_user_message: str | None = None,
        prefer_web_llm: bool = False,
        preferred_web_llm_site: WebLlmSiteId | None = None,
        workspace_trusted_override: bool | None = None,
        automation_approval_policy: Literal[
            "read_only_safe", "pause_and_notify", "scoped_workspace_auto_apply"
        ]
        | None = None,
    ) -> TurnResult:
        batches_acc: list[tuple[SubagentBatchRecord, tuple[SubagentRunRecord, ...]]] = (
            list(turn_batches) if turn_batches is not None else []
        )
        ns_mru = (
            active_ns_mru
            if active_ns_mru is not None
            else [ns for ns in sorted(active_namespaces) if ns not in ALWAYS_ON_NAMESPACES]
        )
        turn_target = self._resolve_prompt_target_for_model(profile, model_id=profile_name)
        allow_subagent = mode == "orchestrator"
        effective_coding_mode = self.get_effective_coding_mode(session_id)
        unlimited_steps = effective_coding_mode == "code"
        doom_tracker = _DoomLoopTracker()
        xml_recovery_count = 0
        local_tool_json_retries = 0
        ephemeral_nudge: str | None = None
        last_mid_compact_step = -999
        auto_compact_threshold = get_auto_compact_threshold(resolved_effort)
        turn_started_mono = time.monotonic()
        turn_file_edits: dict[str, dict[str, Any]] = {}
        _step = -1
        while True:
            _step += 1
            if not unlimited_steps and _step >= self.max_steps:
                break
            catalog_by_canonical, catalog_by_namespace = self._discover_catalog_tools(
                allow_subagent_delegate=allow_subagent
            )
            if profile.supports_tools:
                tools_schema = self._filter_tools_for_namespaces(
                    catalog_by_namespace, active_namespaces
                )
                tool_catalog_block = self._format_tool_catalog_block(
                    catalog_by_namespace, active_namespaces
                )
                jit_micro_rules_block = format_jit_micro_rules_block(active_namespaces)
            else:
                tools_schema = []
                tool_catalog_block = ""
                jit_micro_rules_block = ""

            messages = self._build_openai_messages(
                session_id,
                profile=profile,
                mode=mode,
                turn_memory_context=turn_memory_context,
                turn_skills_context=turn_skills_context,
                turn_workspace_context=turn_workspace_context,
                turn_connectors_context=turn_connectors_context,
                priority_connectors_block=priority_connectors_block,
                tool_catalog_block=tool_catalog_block,
                jit_micro_rules_block=jit_micro_rules_block,
                active_namespaces=active_namespaces if profile.supports_tools else (),
                workspace_trusted_override=workspace_trusted_override,
            )
            if _step == 0 and ephemeral_step0_user_message:
                messages.append({"role": "user", "content": ephemeral_step0_user_message})
            if ephemeral_nudge is not None:
                messages.append({"role": "user", "content": ephemeral_nudge})
                ephemeral_nudge = None
            if clean_attachments:
                for idx in range(len(messages) - 1, -1, -1):
                    if messages[idx].get("role") == "user":
                        if profile.supports_vision and multimodal_uris:
                            text_part = str(messages[idx].get("content") or "")
                            messages[idx]["content"] = build_multimodal_user_content(
                                text_part,
                                multimodal_uris,
                            )
                        elif not profile.supports_vision:
                            paths_note = ", ".join(clean_attachments)
                            messages[idx]["content"] = (
                                f"{messages[idx]['content']}\n\n"
                                f"[Attached local image(s): {paths_note}. "
                                "Use vision__inspect_image if you need to inspect them.]"
                            )
                        break
            step_reasoning_parts: list[str] = []
            step_content_emitted = False
            step_reasoning_emitted = False
            step_reasoning_done_emitted = False

            async def _on_stream_delta(
                kind: str,
                text: str,
                *,
                _cur_step: int = _step,
                _step_reasoning_parts: list[str] = step_reasoning_parts,
            ) -> None:
                nonlocal step_content_emitted, step_reasoning_emitted, step_reasoning_done_emitted
                if not text:
                    return
                if kind == "reasoning":
                    step_reasoning_emitted = True
                    _step_reasoning_parts.append(text)
                    await _emit(
                        on_event,
                        "reasoning_chunk",
                        {"session_id": session_id, "step": _cur_step, "text": text},
                    )
                elif kind == "content":
                    if step_reasoning_emitted and not step_reasoning_done_emitted:
                        step_reasoning_done_emitted = True
                        live_step_reasoning = "".join(_step_reasoning_parts).strip()
                        combined_live = "\n\n".join(
                            p for p in (*accumulated_reasoning, live_step_reasoning) if p
                        )
                        await _emit(
                            on_event,
                            "reasoning_done",
                            {
                                "session_id": session_id,
                                "step": _cur_step,
                                "reasoning_content": combined_live,
                            },
                        )
                    step_content_emitted = True
                    await _emit(
                        on_event,
                        "content_chunk",
                        {"session_id": session_id, "step": _cur_step, "text": text},
                    )

            try:
                response: LLMResponse = await self._call_chat_completion(
                    profile,
                    messages,
                    tools=tools_schema or None,
                    reasoning_effort=resolved_effort,
                    session_id=session_id,
                    on_delta=_on_stream_delta if on_event is not None else None,
                )
            except LocalToolCallJsonParseError as exc:
                if local_tool_json_retries < MAX_LOCAL_TOOL_JSON_PARSE_RETRIES:
                    local_tool_json_retries += 1
                    logger.warning(
                        "Recovering from local tool-call JSON parse error (session=%s, "
                        "retry %d/%d): %s",
                        session_id,
                        local_tool_json_retries,
                        MAX_LOCAL_TOOL_JSON_PARSE_RETRIES,
                        exc.raw_error[:240] or str(exc)[:240],
                    )
                    ephemeral_nudge = (
                        "Your previous tool call failed JSON parsing (likely truncated output "
                        "or unescaped quotes in a large argument string). Retry with smaller, "
                        "valid JSON tool calls: write smaller modular files, or scaffold the "
                        "file cleanly with `coding__code_write` and expand it incrementally "
                        "with `coding__code_edit`."
                    )
                    _step -= 1
                    continue
                graceful_text = (
                    "I stopped after 2 automatic retries because the local model produced "
                    "malformed or truncated tool-call JSON. All earlier completed steps were "
                    "preserved. Try breaking the task into smaller incremental edits, or switch "
                    "this chat to a cloud model."
                )
                await _emit(
                    on_event,
                    "content_chunk",
                    {"session_id": session_id, "step": _step, "text": graceful_text},
                )
                combined_reasoning = "\n\n".join(accumulated_reasoning) or None
                turn_duration_ms = max(0, int((time.monotonic() - turn_started_mono) * 1000))
                assistant_msg = self.db.add_message(
                    session_id,
                    "assistant",
                    graceful_text,
                    reasoning_content=combined_reasoning,
                    tool_trace=tool_trace or None,
                    duration_ms=turn_duration_ms,
                )
                turn_diff_payload = await self._finalize_turn_diff_summary(
                    session_id=session_id,
                    turn_id=parent_turn_user_message_id or assistant_msg.id,
                    message_id=assistant_msg.id,
                    turn_file_edits=turn_file_edits,
                    on_event=on_event,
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
                        "duration_ms": turn_duration_ms,
                        "turn_diff_summary": turn_diff_payload,
                    },
                )
                self._schedule_episodic_summary(session_id, user_profile)
                return TurnResult(
                    session_id=session_id,
                    status="completed",
                    assistant_message=assistant_msg,
                    tool_events=tuple(tool_events),
                    pending_approvals=tuple(pending_approvals),
                    tool_trace=tuple(tool_trace),
                    connector_warnings=tuple(connector_warnings),
                    subagent_batches=tuple(batches_acc),
                )
            raw_prompt_toks = getattr(response, "prompt_tokens", 0) or int(
                (response.usage or {}).get("prompt_tokens") or 0
            )
            raw_comp_toks = getattr(response, "completion_tokens", 0) or int(
                (response.usage or {}).get("completion_tokens") or 0
            )
            if raw_prompt_toks > 0:
                self.db.update_session_token_usage(
                    session_id,
                    raw_prompt_toks,
                    raw_comp_toks,
                    profile.context_window,
                )

            if response.reasoning_content and response.reasoning_content.strip():
                chunk_text = response.reasoning_content.strip()
                accumulated_reasoning.append(chunk_text)
                if not step_reasoning_emitted:
                    await _emit(
                        on_event,
                        "reasoning_chunk",
                        {"session_id": session_id, "step": _step, "text": chunk_text},
                    )
                if not step_reasoning_done_emitted:
                    step_reasoning_done_emitted = True
                    await _emit(
                        on_event,
                        "reasoning_done",
                        {
                            "session_id": session_id,
                            "step": _step,
                            "reasoning_content": "\n\n".join(accumulated_reasoning),
                        },
                    )
            elif step_reasoning_emitted and not step_reasoning_done_emitted:
                live_step_reasoning = "".join(step_reasoning_parts).strip()
                if live_step_reasoning:
                    accumulated_reasoning.append(live_step_reasoning)
                    step_reasoning_done_emitted = True
                    await _emit(
                        on_event,
                        "reasoning_done",
                        {
                            "session_id": session_id,
                            "step": _step,
                            "reasoning_content": "\n\n".join(accumulated_reasoning),
                        },
                    )

            effective_tool_calls = response.tool_calls
            effective_content = response.content

            if not effective_tool_calls and "<tool_call" in (effective_content or "").lower():
                recovered_calls, cleaned_text = extract_xml_tool_calls(
                    effective_content,
                    catalog_by_canonical=catalog_by_canonical,
                    active_namespaces=active_namespaces,
                    step=_step,
                )
                effective_content = cleaned_text
                if xml_recovery_count < MAX_XML_TOOL_RECOVERY_RETRIES:
                    if recovered_calls:
                        xml_recovery_count += 1
                        effective_tool_calls = tuple(recovered_calls)
                    elif unlimited_steps or _step + 1 < self.max_steps:
                        xml_recovery_count += 1
                        ephemeral_nudge = (
                            "Your previous `<tool_call>` block could not be parsed. "
                            "Call tools using valid structured arguments or answer directly."
                        )
                        continue
                if not effective_tool_calls and not effective_content.strip():
                    effective_content = (
                        "Stopped after reaching the tool-call XML recovery retry limit."
                    )

            if not effective_tool_calls:
                if not step_content_emitted and effective_content:
                    await _emit(
                        on_event,
                        "content_chunk",
                        {"session_id": session_id, "step": _step, "text": effective_content},
                    )
                combined_reasoning = "\n\n".join(accumulated_reasoning) or None
                turn_duration_ms = max(0, int((time.monotonic() - turn_started_mono) * 1000))
                assistant_msg = self.db.add_message(
                    session_id,
                    "assistant",
                    effective_content,
                    reasoning_content=combined_reasoning,
                    tool_trace=tool_trace or None,
                    duration_ms=turn_duration_ms,
                )
                turn_diff_payload = await self._finalize_turn_diff_summary(
                    session_id=session_id,
                    turn_id=parent_turn_user_message_id or assistant_msg.id,
                    message_id=assistant_msg.id,
                    turn_file_edits=turn_file_edits,
                    on_event=on_event,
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
                        "duration_ms": turn_duration_ms,
                        "turn_diff_summary": turn_diff_payload,
                    },
                )
                self._schedule_episodic_summary(session_id, user_profile)
                return TurnResult(
                    session_id=session_id,
                    status="completed",
                    assistant_message=assistant_msg,
                    tool_events=tuple(tool_events),
                    pending_approvals=tuple(pending_approvals),
                    tool_trace=tuple(tool_trace),
                    connector_warnings=tuple(connector_warnings),
                    subagent_batches=tuple(batches_acc),
                )

            self.db.add_message(
                session_id,
                "assistant",
                effective_content,
                reasoning_content=response.reasoning_content,
                tool_calls=_serialize_openai_tool_calls(effective_tool_calls),
            )
            active_batch_calls[:] = [(tc.id, tc.name) for tc in effective_tool_calls]
            responded_call_ids.clear()
            abort_corrupted_tool: str | None = None
            abort_corrupted_detail: str | None = None
            doom_stop_info: tuple[str, str] | None = None

            async def _record_doom_outcome(
                tool_name_rec: str,
                args_rec: Any,
                *,
                is_failure: bool,
                err_sig: str = "",
                output_text: str = "",
            ) -> None:
                nonlocal ephemeral_nudge, doom_stop_info
                action = doom_tracker.record(
                    tool_name=tool_name_rec,
                    args=args_rec,
                    is_failure=is_failure,
                    error_signature=err_sig,
                    output_text=output_text,
                )
                if action == "nudge":
                    ephemeral_nudge = (
                        f"Doom-loop warning: you repeated a failing tool call (`{tool_name_rec}`) "
                        "4 times with identical errors and zero workspace progress. "
                        "Inspect the error carefully and try a different approach or ask the user."
                    )
                elif action == "soft_stop":
                    doom_stop_info = (tool_name_rec, err_sig)

            for tc in effective_tool_calls:
                try:
                    canonical_name = wire_to_canonical_name(tc.name)
                except ValueError:
                    canonical_name = tc.name

                args, parse_error = _parse_tool_arguments(tc.arguments_raw)
                extra_secrets = self.memory_manager._extra_secrets()
                trace_args: Any = _redact_audit_value(
                    args if args is not None else {"raw": tc.arguments_raw},
                    extra_secrets,
                )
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
                    _, parse_action = classify_activity(
                        "tool_call",
                        canonical_name,
                        "unknown",
                        session_id=session_id,
                    )
                    parse_target = extract_target_resource(
                        canonical_name,
                        {"raw": tc.arguments_raw},
                        extra_secrets=extra_secrets,
                    )
                    audit = self.db.record_audit_event(
                        session_id=session_id,
                        tool_name=canonical_name,
                        arguments=_redact_audit_value({"raw": tc.arguments_raw}, extra_secrets),
                        policy_tier="unknown",
                        decision=PolicyDecision.DENY.value,
                        approval_status="denied",
                        error_text=redact_secrets(parse_error, extra_secrets=extra_secrets),
                        event_scope="agent_chat",
                        action_type=parse_action,
                        target_resource=parse_target,
                        model_profile=profile_name,
                    )
                    self._append_tool_message(
                        session_id,
                        tool_call_id=tc.id,
                        wire_name=tc.name,
                        content=json.dumps({"ok": False, "error": parse_error}),
                    )
                    responded_call_ids.add(tc.id)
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
                    await _record_doom_outcome(
                        canonical_name,
                        {"raw": tc.arguments_raw},
                        is_failure=True,
                        err_sig=parse_error,
                    )
                    continue

                args = self._normalize_local_tool_args(
                    canonical_name,
                    args,
                    session_id=session_id,
                )

                if canonical_name in catalog_by_canonical:
                    tool_ns = canonical_name.split(".", 1)[0]
                    if tool_ns != "tools" and tool_ns not in active_namespaces:
                        active_namespaces.add(tool_ns)
                        self._touch_and_enforce_namespace_cap(
                            active_namespaces,
                            ns_mru,
                            [tool_ns],
                            prompt_tier=turn_target.tier,
                            base_pinned=pinned_namespaces,
                            session_id=session_id,
                            protect_newly_activated=[tool_ns],
                        )
                        schema_err = _validate_tool_arguments(
                            catalog_by_canonical[canonical_name], args
                        )
                        if schema_err is not None:
                            safe_args = _redact_audit_value(args, extra_secrets)
                            hint_text = (
                                f"Toolset '{tool_ns}' is now active with full schemas loaded. "
                                f"Retry {tc.name} with valid arguments: {schema_err}"
                            )
                            _, retry_action = classify_activity(
                                "tool_call",
                                canonical_name,
                                "tier_0_read_only",
                                session_id=session_id,
                            )
                            retry_target = extract_target_resource(
                                canonical_name,
                                args,
                                extra_secrets=extra_secrets,
                            )
                            audit = self.db.record_audit_event(
                                session_id=session_id,
                                tool_name=canonical_name,
                                arguments=safe_args,
                                policy_tier="schema_retry",
                                decision=PolicyDecision.DENY.value,
                                approval_status="denied",
                                error_text=redact_secrets(hint_text, extra_secrets=extra_secrets),
                                event_scope="agent_chat",
                                action_type=retry_action,
                                target_resource=retry_target,
                                model_profile=profile_name,
                            )
                            self._append_tool_message(
                                session_id,
                                tool_call_id=tc.id,
                                wire_name=tc.name,
                                content=json.dumps(
                                    {
                                        "ok": False,
                                        "auto_activated": tool_ns,
                                        "retry_required": True,
                                        "error": schema_err,
                                        "hint": hint_text,
                                    }
                                ),
                            )
                            responded_call_ids.add(tc.id)
                            event = ToolEvent(
                                audit_id=audit.id,
                                tool_name=canonical_name,
                                policy_tier="schema_retry",
                                decision=PolicyDecision.DENY.value,
                                approval_status="denied",
                                error_text=hint_text,
                            )
                            tool_events.append(event)
                            trace_entry = {
                                "call_id": tc.id,
                                "tool_name": canonical_name,
                                "arguments": safe_args,
                                "output": hint_text,
                                "tier": "schema_retry",
                                "decision": PolicyDecision.DENY.value,
                                "duration_ms": None,
                                "status": "error",
                            }
                            tool_trace.append(trace_entry)
                            await _emit(
                                on_event,
                                "tool_call_finished",
                                {"session_id": session_id, **trace_entry},
                            )
                            await _emit(on_event, "tool_event", asdict(event))
                            await _record_doom_outcome(
                                canonical_name,
                                args,
                                is_failure=True,
                                err_sig=schema_err,
                            )
                            continue

                    elif tool_ns != "tools" and tool_ns not in ALWAYS_ON_NAMESPACES:
                        self._touch_and_enforce_namespace_cap(
                            active_namespaces,
                            ns_mru,
                            [tool_ns],
                            prompt_tier=turn_target.tier,
                            base_pinned=pinned_namespaces,
                            session_id=session_id,
                        )

                evaluation = self._evaluate_policy(canonical_name, args)
                tier_label = (
                    evaluation.tier.value if evaluation.tier is not None else "unregistered"
                )
                _, activity_action = classify_activity(
                    "tool_call",
                    canonical_name,
                    tier_label,
                    session_id=session_id,
                )
                target_res = extract_target_resource(
                    canonical_name,
                    args,
                    extra_secrets=extra_secrets,
                )
                safe_args = _redact_audit_value(args, extra_secrets)

                if (
                    canonical_name.startswith("coding.")
                    and evaluation.decision is not PolicyDecision.DENY
                ):
                    if automation_approval_policy == "read_only_safe" and canonical_name in {
                        "coding.code_write",
                        "coding.code_edit",
                        "coding.code_mkdir",
                        "coding.code_bg_start",
                    }:
                        deny_reason = "Denied by automation policy: read_only_safe"
                        audit = self.db.record_audit_event(
                            session_id=session_id,
                            tool_name=canonical_name,
                            arguments=safe_args,
                            policy_tier=tier_label,
                            decision=PolicyDecision.DENY.value,
                            approval_status="denied",
                            error_text=deny_reason,
                            event_scope="agent_chat",
                            action_type=activity_action,
                            target_resource=target_res,
                            model_profile=profile_name,
                        )
                        self._append_tool_message(
                            session_id,
                            tool_call_id=tc.id,
                            wire_name=tc.name,
                            content=json.dumps(
                                {
                                    "ok": False,
                                    "policy_denied": True,
                                    "reason": deny_reason,
                                }
                            ),
                        )
                        responded_call_ids.add(tc.id)
                        event = ToolEvent(
                            audit_id=audit.id,
                            tool_name=canonical_name,
                            policy_tier=tier_label,
                            decision=PolicyDecision.DENY.value,
                            approval_status="denied",
                            error_text=deny_reason,
                        )
                        trace_entry = {
                            "call_id": tc.id,
                            "tool_name": canonical_name,
                            "arguments": safe_args,
                            "output": deny_reason,
                            "tier": tier_label,
                            "decision": PolicyDecision.DENY.value,
                            "duration_ms": None,
                            "status": "denied",
                        }
                        tool_events.append(event)
                        tool_trace.append(trace_entry)
                        await _emit(
                            on_event,
                            "tool_call_finished",
                            {"session_id": session_id, **trace_entry},
                        )
                        await _emit(on_event, "tool_event", asdict(event))
                        await _record_doom_outcome(
                            canonical_name,
                            args,
                            is_failure=True,
                            err_sig=deny_reason,
                        )
                        continue
                    gate_action, gate_payload, gate_preview = self._evaluate_coding_gate(
                        canonical_name,
                        args,
                        session_id=session_id,
                    )
                    if gate_action == "deny":
                        safe_err = json.dumps(gate_payload or {"ok": False, "error": "Denied"})
                        err_reason = str(
                            (gate_payload or {}).get("error") or "Denied by coding mode/policy"
                        )
                        audit = self.db.record_audit_event(
                            session_id=session_id,
                            tool_name=canonical_name,
                            arguments=safe_args,
                            policy_tier=tier_label,
                            decision=PolicyDecision.DENY.value,
                            approval_status="denied",
                            error_text=err_reason,
                            event_scope="agent_chat",
                            action_type=activity_action,
                            target_resource=target_res,
                            model_profile=profile_name,
                        )
                        self._append_tool_message(
                            session_id,
                            tool_call_id=tc.id,
                            wire_name=tc.name,
                            content=safe_err,
                        )
                        responded_call_ids.add(tc.id)
                        event = ToolEvent(
                            audit_id=audit.id,
                            tool_name=canonical_name,
                            policy_tier=tier_label,
                            decision=PolicyDecision.DENY.value,
                            approval_status="denied",
                            error_text=err_reason,
                        )
                        trace_entry = {
                            "call_id": tc.id,
                            "tool_name": canonical_name,
                            "arguments": safe_args,
                            "output": err_reason,
                            "tier": tier_label,
                            "decision": PolicyDecision.DENY.value,
                            "duration_ms": None,
                            "status": "denied",
                        }
                        tool_events.append(event)
                        tool_trace.append(trace_entry)
                        await _emit(
                            on_event,
                            "tool_call_finished",
                            {"session_id": session_id, **trace_entry},
                        )
                        await _emit(on_event, "tool_event", asdict(event))
                        await _record_doom_outcome(
                            canonical_name,
                            args,
                            is_failure=True,
                            err_sig=err_reason,
                        )
                        continue
                    if canonical_name == "coding.code_edit" and gate_action in {"allow", "approve"}:
                        rbe_err = self.check_read_before_edit(
                            str(args.get("path") or ""),
                            session_id=session_id,
                        )
                        if rbe_err is not None:
                            rbe_json = json.dumps(rbe_err)
                            self._append_tool_message(
                                session_id,
                                tool_call_id=tc.id,
                                wire_name=tc.name,
                                content=rbe_json,
                            )
                            responded_call_ids.add(tc.id)
                            trace_entry = {
                                "call_id": tc.id,
                                "tool_name": canonical_name,
                                "arguments": safe_args,
                                "output": rbe_err["message"],
                                "tier": tier_label,
                                "decision": "read_before_edit_required",
                                "duration_ms": None,
                                "status": "error",
                            }
                            tool_trace.append(trace_entry)
                            await _emit(
                                on_event,
                                "tool_call_finished",
                                {"session_id": session_id, **trace_entry},
                            )
                            await _record_doom_outcome(
                                canonical_name,
                                args,
                                is_failure=True,
                                err_sig=rbe_err["message"],
                            )
                            continue
                    if gate_action == "approve" and gate_payload is not None:
                        if automation_approval_policy in {
                            "read_only_safe",
                            "scoped_workspace_auto_apply",
                        }:
                            deny_reason = (
                                "Denied by automation policy: read_only_safe"
                                if automation_approval_policy == "read_only_safe"
                                else "Denied by automation policy: action requires interactive "
                                "approval outside scoped_workspace_auto_apply"
                            )
                            deny_tier = (
                                PolicyTier.TIER_1_NETWORK.value
                                if gate_payload.get("kind") == "coding_network"
                                else PolicyTier.TIER_1_LOCAL_WRITE.value
                            )
                            audit = self.db.record_audit_event(
                                session_id=session_id,
                                tool_name=canonical_name,
                                arguments=safe_args,
                                policy_tier=deny_tier,
                                decision=PolicyDecision.DENY.value,
                                approval_status="denied",
                                error_text=deny_reason,
                                event_scope="agent_chat",
                                action_type="local_write",
                                target_resource=str(
                                    gate_payload.get("path")
                                    or gate_payload.get("command")
                                    or target_res
                                ),
                                model_profile=profile_name,
                            )
                            self._append_tool_message(
                                session_id,
                                tool_call_id=tc.id,
                                wire_name=tc.name,
                                content=json.dumps(
                                    {
                                        "ok": False,
                                        "policy_denied": True,
                                        "reason": deny_reason,
                                    }
                                ),
                            )
                            responded_call_ids.add(tc.id)
                            event = ToolEvent(
                                audit_id=audit.id,
                                tool_name=canonical_name,
                                policy_tier=deny_tier,
                                decision=PolicyDecision.DENY.value,
                                approval_status="denied",
                                error_text=deny_reason,
                            )
                            trace_entry = {
                                "call_id": tc.id,
                                "tool_name": canonical_name,
                                "arguments": safe_args,
                                "output": deny_reason,
                                "tier": deny_tier,
                                "decision": PolicyDecision.DENY.value,
                                "duration_ms": None,
                                "status": "denied",
                            }
                            tool_events.append(event)
                            tool_trace.append(trace_entry)
                            await _emit(
                                on_event,
                                "tool_call_finished",
                                {"session_id": session_id, **trace_entry},
                            )
                            await _emit(on_event, "tool_event", asdict(event))
                            await _record_doom_outcome(
                                canonical_name,
                                args,
                                is_failure=True,
                                err_sig=deny_reason,
                            )
                            continue
                        approval_payload = {
                            **gate_payload,
                            "call_id": tc.id,
                            "model_profile": profile_name,
                            "reasoning_effort": resolved_effort,
                            "parent_turn_user_message_id": parent_turn_user_message_id,
                        }
                        approval_tier = (
                            PolicyTier.TIER_1_NETWORK.value
                            if gate_payload.get("kind") == "coding_network"
                            else PolicyTier.TIER_1_LOCAL_WRITE.value
                        )
                        ap_audit = self.db.record_audit_event(
                            session_id=session_id,
                            tool_name=canonical_name,
                            arguments=safe_args,
                            policy_tier=approval_tier,
                            decision=PolicyDecision.REQUIRE_APPROVAL.value,
                            dry_run_preview=gate_preview,
                            approval_status=ApprovalStatus.PENDING.value,
                            event_scope="agent_chat",
                            action_type="local_write",
                            target_resource=str(
                                gate_payload.get("path")
                                or gate_payload.get("command")
                                or target_res
                            ),
                            model_profile=profile_name,
                        )
                        approval = self.db.create_approval(
                            audit_id=ap_audit.id,
                            session_id=session_id,
                            tool_name=canonical_name,
                            arguments=args,
                            policy_tier=approval_tier,
                            dry_run_preview=gate_preview,
                            payload_preview=approval_payload,
                            requires_send_pin=False,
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
                                    **gate_payload,
                                }
                            ),
                        )
                        responded_call_ids.add(tc.id)
                        pending_approvals.append(approval)
                        preview_summary = _truncate_summary(gate_preview)
                        event = ToolEvent(
                            audit_id=ap_audit.id,
                            tool_name=canonical_name,
                            policy_tier=approval_tier,
                            decision=PolicyDecision.REQUIRE_APPROVAL.value,
                            approval_status=ApprovalStatus.PENDING.value,
                            result_summary=preview_summary,
                        )
                        trace_entry = {
                            "call_id": tc.id,
                            "tool_name": canonical_name,
                            "arguments": safe_args,
                            "output": preview_summary,
                            "tier": approval_tier,
                            "decision": PolicyDecision.REQUIRE_APPROVAL.value,
                            "duration_ms": None,
                            "status": "awaiting_approval",
                        }
                        tool_events.append(event)
                        tool_trace.append(trace_entry)
                        await _emit(
                            on_event,
                            "tool_call_finished",
                            {"session_id": session_id, **trace_entry},
                        )
                        await _emit(on_event, "tool_event", asdict(event))
                        await self._emit_with_global(
                            on_event,
                            "approval_required",
                            {
                                "approval_id": approval.id,
                                "audit_id": approval.audit_id,
                                "session_id": session_id,
                                "call_id": tc.id,
                                "tool_name": approval.tool_name,
                                "arguments": safe_args,
                                "policy_tier": approval.policy_tier,
                                "dry_run_preview": approval.dry_run_preview,
                                "payload_sha256": approval.payload_sha256,
                                "payload_preview": approval_payload,
                                "requires_send_pin": False,
                            },
                        )
                        continue
                    # gate_action == "allow": execute immediately with staging/history tracking.
                    audit = self.db.record_audit_event(
                        session_id=session_id,
                        tool_name=canonical_name,
                        arguments=safe_args,
                        policy_tier=tier_label,
                        decision=PolicyDecision.AUTO_ALLOW.value,
                        approval_status="auto_allowed",
                        event_scope="agent_chat",
                        action_type=activity_action,
                        target_resource=target_res,
                        model_profile=profile_name,
                    )
                    t0 = time.perf_counter()
                    try:
                        run_id = parent_turn_user_message_id or session_id
                        raw_output = await self._execute_coding_tool_tracked(
                            canonical_name,
                            dict(args),
                            session_id=session_id,
                            run_id=run_id,
                            decision_label="auto_allowed",
                            on_event=on_event,
                            turn_file_edits=turn_file_edits,
                        )
                        tool_output = redact_secrets(raw_output, extra_secrets=extra_secrets)
                        elapsed_ms = int((time.perf_counter() - t0) * 1000)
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
                        responded_call_ids.add(tc.id)
                        event = ToolEvent(
                            audit_id=audit.id,
                            tool_name=canonical_name,
                            policy_tier=tier_label,
                            decision=PolicyDecision.AUTO_ALLOW.value,
                            approval_status="auto_allowed",
                            result_summary=summary,
                            duration_ms=elapsed_ms,
                        )
                        trace_entry = {
                            "call_id": tc.id,
                            "tool_name": canonical_name,
                            "arguments": safe_args,
                            "output": summary,
                            "tier": tier_label,
                            "decision": PolicyDecision.AUTO_ALLOW.value,
                            "duration_ms": elapsed_ms,
                            "status": "completed",
                        }
                    except Exception as exc:
                        elapsed_ms = int((time.perf_counter() - t0) * 1000)
                        err_text = redact_secrets(str(exc), extra_secrets=extra_secrets)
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
                        responded_call_ids.add(tc.id)
                        event = ToolEvent(
                            audit_id=audit.id,
                            tool_name=canonical_name,
                            policy_tier=tier_label,
                            decision=PolicyDecision.AUTO_ALLOW.value,
                            approval_status="auto_allowed",
                            error_text=err_text,
                            duration_ms=elapsed_ms,
                        )
                        trace_entry = {
                            "call_id": tc.id,
                            "tool_name": canonical_name,
                            "arguments": safe_args,
                            "output": _truncate_summary(err_text),
                            "tier": tier_label,
                            "decision": PolicyDecision.AUTO_ALLOW.value,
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
                    if trace_entry.get("status") == "error":
                        await _record_doom_outcome(
                            canonical_name,
                            args,
                            is_failure=True,
                            err_sig=str(trace_entry.get("output") or ""),
                        )
                    else:
                        is_fail, fail_sig = _inspect_tool_outcome(canonical_name, tool_output)
                        await _record_doom_outcome(
                            canonical_name,
                            args,
                            is_failure=is_fail,
                            err_sig=fail_sig,
                            output_text=tool_output,
                        )
                    continue

                if evaluation.decision is PolicyDecision.DENY:
                    raw_reason = (
                        self._build_unregistered_tool_hint(
                            tc.name,
                            catalog_by_namespace=catalog_by_namespace,
                            active_namespaces=active_namespaces,
                            fallback_reason=evaluation.reason,
                        )
                        if evaluation.tier is None
                        else evaluation.reason
                    )
                    safe_reason = redact_secrets(raw_reason, extra_secrets=extra_secrets)
                    audit = self.db.record_audit_event(
                        session_id=session_id,
                        tool_name=canonical_name,
                        arguments=safe_args,
                        policy_tier=tier_label,
                        decision=evaluation.decision.value,
                        approval_status="denied",
                        error_text=safe_reason,
                        event_scope="agent_chat",
                        action_type=activity_action,
                        target_resource=target_res,
                        model_profile=profile_name,
                    )
                    self._append_tool_message(
                        session_id,
                        tool_call_id=tc.id,
                        wire_name=tc.name,
                        content=json.dumps(
                            {
                                "ok": False,
                                "policy_denied": True,
                                "reason": safe_reason,
                            }
                        ),
                    )
                    responded_call_ids.add(tc.id)
                    event = ToolEvent(
                        audit_id=audit.id,
                        tool_name=canonical_name,
                        policy_tier=tier_label,
                        decision=evaluation.decision.value,
                        approval_status="denied",
                        error_text=safe_reason,
                    )
                    tool_events.append(event)
                    trace_entry = {
                        "call_id": tc.id,
                        "tool_name": canonical_name,
                        "arguments": safe_args,
                        "output": safe_reason,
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
                    await _record_doom_outcome(
                        canonical_name,
                        args,
                        is_failure=True,
                        err_sig=safe_reason,
                    )
                    continue

                if evaluation.decision is PolicyDecision.AUTO_ALLOW:
                    audit = self.db.record_audit_event(
                        session_id=session_id,
                        tool_name=canonical_name,
                        arguments=safe_args,
                        policy_tier=tier_label,
                        decision=evaluation.decision.value,
                        approval_status="auto_allowed",
                        event_scope="agent_chat",
                        action_type=activity_action,
                        target_resource=target_res,
                        model_profile=profile_name,
                    )
                    t0 = time.perf_counter()
                    try:
                        if canonical_name == "subagent.delegate":
                            if not allow_subagent:
                                raise ValueError(
                                    "subagent.delegate is only available when session "
                                    "mode is 'orchestrator'."
                                )
                            batch_outcome = await self.subagent_executor.run_batch(
                                session_id=session_id,
                                coordinator_tool_call_id=tc.id,
                                coordinator_model_profile=profile_name,
                                parent_turn_user_message_id=parent_turn_user_message_id,
                                raw_tasks=args.get("tasks"),
                                on_event=on_event,
                                prefer_web_llm=prefer_web_llm,
                                preferred_web_llm_site=preferred_web_llm_site,
                                workspace_trusted_override=workspace_trusted_override,
                                reasoning_effort=session_reasoning_effort or resolved_effort,
                                turn_file_edits=turn_file_edits,
                            )
                            batches_acc.append((batch_outcome.batch, batch_outcome.runs))
                            tool_output = batch_outcome.combined_output_json
                            elapsed_ms = int((time.perf_counter() - t0) * 1000)
                            summary = _truncate_summary(tool_output)
                            if batch_outcome.status == "awaiting_approval":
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
                                responded_call_ids.add(tc.id)
                                pending_approvals.extend(batch_outcome.pending_approvals)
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
                                    "arguments": safe_args,
                                    "output": summary,
                                    "tier": tier_label,
                                    "decision": evaluation.decision.value,
                                    "duration_ms": elapsed_ms,
                                    "status": "awaiting_approval",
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
                        elif canonical_name == "tools.activate":
                            raw_output = self._execute_tools_activate(
                                args,
                                active_namespaces=active_namespaces,
                                by_namespace=catalog_by_namespace,
                                session_id=session_id,
                                active_ns_mru=ns_mru,
                                prompt_tier=turn_target.tier,
                                pinned_namespaces=pinned_namespaces,
                            )
                            tool_output = redact_secrets(raw_output, extra_secrets=extra_secrets)
                            elapsed_ms = int((time.perf_counter() - t0) * 1000)
                            summary = _truncate_summary(tool_output)
                        else:
                            raw_output = await self._execute_tool(
                                canonical_name,
                                args,
                                session_id=session_id,
                                prefer_web_llm=prefer_web_llm,
                                preferred_web_llm_site=preferred_web_llm_site,
                                on_event=on_event,
                                workspace_trusted_override=workspace_trusted_override,
                            )
                            tool_output = redact_secrets(raw_output, extra_secrets=extra_secrets)
                            elapsed_ms = int((time.perf_counter() - t0) * 1000)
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
                        responded_call_ids.add(tc.id)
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
                            "arguments": safe_args,
                            "output": summary,
                            "tier": tier_label,
                            "decision": evaluation.decision.value,
                            "duration_ms": elapsed_ms,
                            "status": "completed",
                        }
                    except (_BrowserPauseRequired, _BrowserDirectDomainPauseRequired) as pause_exc:
                        elapsed_ms = int((time.perf_counter() - t0) * 1000)
                        if automation_approval_policy in {
                            "read_only_safe",
                            "scoped_workspace_auto_apply",
                        }:
                            deny_reason = (
                                "Denied by automation policy: read_only_safe"
                                if automation_approval_policy == "read_only_safe"
                                else "Denied by automation policy: action requires interactive "
                                "approval outside scoped_workspace_auto_apply"
                            )
                            self.db.update_audit_result(
                                audit.id,
                                error_text=deny_reason,
                                duration_ms=elapsed_ms,
                            )
                            self._append_tool_message(
                                session_id,
                                tool_call_id=tc.id,
                                wire_name=tc.name,
                                content=json.dumps(
                                    {
                                        "ok": False,
                                        "policy_denied": True,
                                        "reason": deny_reason,
                                    }
                                ),
                            )
                            responded_call_ids.add(tc.id)
                            event = ToolEvent(
                                audit_id=audit.id,
                                tool_name=canonical_name,
                                policy_tier=PolicyTier.TIER_1_LOCAL_WRITE.value,
                                decision=PolicyDecision.DENY.value,
                                approval_status="denied",
                                error_text=deny_reason,
                                duration_ms=elapsed_ms,
                            )
                            trace_entry = {
                                "call_id": tc.id,
                                "tool_name": canonical_name,
                                "arguments": safe_args,
                                "output": deny_reason,
                                "tier": PolicyTier.TIER_1_LOCAL_WRITE.value,
                                "decision": PolicyDecision.DENY.value,
                                "duration_ms": elapsed_ms,
                                "status": "denied",
                            }
                            tool_events.append(event)
                            tool_trace.append(trace_entry)
                            await _emit(
                                on_event,
                                "tool_call_finished",
                                {"session_id": session_id, **trace_entry},
                            )
                            await _emit(on_event, "tool_event", asdict(event))
                            await _record_doom_outcome(
                                canonical_name,
                                args,
                                is_failure=True,
                                err_sig=deny_reason,
                            )
                            continue
                        payload_preview, ap_args, dry_run_preview = (
                            self._build_browser_pause_payload(
                                canonical_name=canonical_name,
                                pause_exc=pause_exc,
                                solo_browser_turn=False,
                            )
                        )
                        ap_audit = self.db.record_audit_event(
                            session_id=session_id,
                            tool_name=canonical_name,
                            arguments=_redact_audit_value(ap_args, extra_secrets),
                            policy_tier=PolicyTier.TIER_1_LOCAL_WRITE.value,
                            decision=PolicyDecision.REQUIRE_APPROVAL.value,
                            dry_run_preview=dry_run_preview,
                            approval_status=ApprovalStatus.PENDING.value,
                            event_scope="agent_chat",
                            action_type="local_write",
                            target_resource=str(
                                payload_preview.get("domain")
                                or payload_preview.get("url")
                                or target_res
                            ),
                            model_profile=profile_name,
                        )
                        approval = self.db.create_approval(
                            audit_id=ap_audit.id,
                            session_id=session_id,
                            tool_name=canonical_name,
                            arguments=ap_args,
                            policy_tier=PolicyTier.TIER_1_LOCAL_WRITE.value,
                            dry_run_preview=dry_run_preview,
                            payload_preview=payload_preview,
                            requires_send_pin=False,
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
                                    **payload_preview,
                                }
                            ),
                        )
                        responded_call_ids.add(tc.id)
                        pending_approvals.append(approval)
                        preview_summary = _truncate_summary(dry_run_preview)
                        event = ToolEvent(
                            audit_id=ap_audit.id,
                            tool_name=canonical_name,
                            policy_tier=PolicyTier.TIER_1_LOCAL_WRITE.value,
                            decision=PolicyDecision.REQUIRE_APPROVAL.value,
                            approval_status=ApprovalStatus.PENDING.value,
                            result_summary=preview_summary,
                            duration_ms=elapsed_ms,
                        )
                        trace_entry = {
                            "call_id": tc.id,
                            "tool_name": canonical_name,
                            "arguments": safe_args,
                            "output": preview_summary,
                            "tier": PolicyTier.TIER_1_LOCAL_WRITE.value,
                            "decision": PolicyDecision.REQUIRE_APPROVAL.value,
                            "duration_ms": elapsed_ms,
                            "status": "awaiting_approval",
                        }
                        tool_events.append(event)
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
                                "payload_sha256": approval.payload_sha256,
                                "payload_preview": payload_preview,
                                "requires_send_pin": False,
                            },
                        )
                        continue
                    except Exception as exc:
                        elapsed_ms = int((time.perf_counter() - t0) * 1000)
                        err_text = redact_secrets(str(exc), extra_secrets=extra_secrets)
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
                        responded_call_ids.add(tc.id)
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
                            "arguments": safe_args,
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
                    if trace_entry.get("status") == "error":
                        await _record_doom_outcome(
                            canonical_name,
                            args,
                            is_failure=True,
                            err_sig=str(trace_entry.get("output") or ""),
                        )
                    else:
                        is_fail, fail_sig = _inspect_tool_outcome(canonical_name, tool_output)
                        await _record_doom_outcome(
                            canonical_name,
                            args,
                            is_failure=is_fail,
                            err_sig=fail_sig,
                            output_text=tool_output,
                        )
                    continue

                # Deterministic write-argument sanity guard BEFORE precheck/approval creation
                sanity_err = _validate_write_tool_arguments(canonical_name, args)
                if sanity_err is not None:
                    safe_sanity = redact_secrets(sanity_err, extra_secrets=extra_secrets)
                    audit = self.db.record_audit_event(
                        session_id=session_id,
                        tool_name=canonical_name,
                        arguments=safe_args,
                        policy_tier=tier_label,
                        decision=PolicyDecision.DENY.value,
                        approval_status="denied",
                        error_text=safe_sanity,
                        event_scope="agent_chat",
                        action_type=activity_action,
                        target_resource=target_res,
                        model_profile=profile_name,
                    )
                    self._append_tool_message(
                        session_id,
                        tool_call_id=tc.id,
                        wire_name=tc.name,
                        content=json.dumps(
                            {
                                "ok": False,
                                "error": "corrupted_or_invalid_arguments",
                                "detail": safe_sanity,
                            }
                        ),
                    )
                    responded_call_ids.add(tc.id)
                    event = ToolEvent(
                        audit_id=audit.id,
                        tool_name=canonical_name,
                        policy_tier=tier_label,
                        decision=PolicyDecision.DENY.value,
                        approval_status="denied",
                        error_text=safe_sanity,
                    )
                    tool_events.append(event)
                    trace_entry = {
                        "call_id": tc.id,
                        "tool_name": canonical_name,
                        "arguments": safe_args,
                        "output": safe_sanity,
                        "tier": tier_label,
                        "decision": PolicyDecision.DENY.value,
                        "duration_ms": None,
                        "status": "error",
                    }
                    tool_trace.append(trace_entry)
                    await _emit(
                        on_event,
                        "tool_call_finished",
                        {"session_id": session_id, **trace_entry},
                    )
                    await _emit(on_event, "tool_event", asdict(event))
                    retries = sanity_retries_by_tool.get(canonical_name, 0)
                    if retries < 1:
                        sanity_retries_by_tool[canonical_name] = retries + 1
                        continue
                    abort_corrupted_tool = canonical_name
                    abort_corrupted_detail = safe_sanity
                    continue

                # Unattended automation policies that do not pause auto-deny approval-gated tools
                if automation_approval_policy in {
                    "read_only_safe",
                    "scoped_workspace_auto_apply",
                }:
                    deny_reason = (
                        "Denied by automation policy: read_only_safe"
                        if automation_approval_policy == "read_only_safe"
                        else "Denied by automation policy: action requires interactive "
                        "approval outside scoped_workspace_auto_apply"
                    )
                    audit = self.db.record_audit_event(
                        session_id=session_id,
                        tool_name=canonical_name,
                        arguments=safe_args,
                        policy_tier=tier_label,
                        decision=PolicyDecision.DENY.value,
                        approval_status="denied",
                        error_text=deny_reason,
                        event_scope="agent_chat",
                        action_type=activity_action,
                        target_resource=target_res,
                        model_profile=profile_name,
                    )
                    self._append_tool_message(
                        session_id,
                        tool_call_id=tc.id,
                        wire_name=tc.name,
                        content=json.dumps(
                            {
                                "ok": False,
                                "policy_denied": True,
                                "reason": deny_reason,
                            }
                        ),
                    )
                    responded_call_ids.add(tc.id)
                    event = ToolEvent(
                        audit_id=audit.id,
                        tool_name=canonical_name,
                        policy_tier=tier_label,
                        decision=PolicyDecision.DENY.value,
                        approval_status="denied",
                        error_text=deny_reason,
                    )
                    trace_entry = {
                        "call_id": tc.id,
                        "tool_name": canonical_name,
                        "arguments": safe_args,
                        "output": deny_reason,
                        "tier": tier_label,
                        "decision": PolicyDecision.DENY.value,
                        "duration_ms": None,
                        "status": "denied",
                    }
                    tool_events.append(event)
                    tool_trace.append(trace_entry)
                    await _emit(
                        on_event,
                        "tool_call_finished",
                        {"session_id": session_id, **trace_entry},
                    )
                    await _emit(on_event, "tool_event", asdict(event))
                    await _record_doom_outcome(
                        canonical_name,
                        args,
                        is_failure=True,
                        err_sig=deny_reason,
                    )
                    continue

                # Pre-check Google/GitHub account write guards BEFORE creating approval
                bound_args, resolved_external_account, account_guard_err, _ = (
                    self._precheck_external_write_account(canonical_name, args)
                )
                if account_guard_err is not None:
                    safe_reason = redact_secrets(account_guard_err, extra_secrets=extra_secrets)
                    audit = self.db.record_audit_event(
                        session_id=session_id,
                        tool_name=canonical_name,
                        arguments=safe_args,
                        policy_tier=tier_label,
                        decision=PolicyDecision.DENY.value,
                        approval_status="denied",
                        error_text=safe_reason,
                        event_scope="agent_chat",
                        action_type=activity_action,
                        target_resource=target_res,
                        model_profile=profile_name,
                    )
                    self._append_tool_message(
                        session_id,
                        tool_call_id=tc.id,
                        wire_name=tc.name,
                        content=json.dumps(
                            {
                                "ok": False,
                                "policy_denied": True,
                                "reason": safe_reason,
                            }
                        ),
                    )
                    responded_call_ids.add(tc.id)
                    event = ToolEvent(
                        audit_id=audit.id,
                        tool_name=canonical_name,
                        policy_tier=tier_label,
                        decision=PolicyDecision.DENY.value,
                        approval_status="denied",
                        error_text=safe_reason,
                    )
                    tool_events.append(event)
                    trace_entry = {
                        "call_id": tc.id,
                        "tool_name": canonical_name,
                        "arguments": safe_args,
                        "output": safe_reason,
                        "tier": tier_label,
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

                safe_bound_args = _redact_audit_value(bound_args, extra_secrets)

                # Tier 1 / Tier 2 / Tier 3: obtain deterministic preview
                is_tier3 = bool(
                    evaluation.requires_send_pin
                    or evaluation.tier is PolicyTier.TIER_3_EXTERNAL_SEND_WRITE
                )
                payload_sha256 = (
                    compute_payload_sha256(canonical_name, bound_args) if is_tier3 else ""
                )
                payload_preview: dict[str, Any] | None = (
                    build_payload_preview(
                        canonical_name,
                        bound_args,
                        extra_secrets=extra_secrets,
                        resolved_account=resolved_external_account,
                    )
                    if (is_tier3 or resolved_external_account is not None)
                    else None
                )
                if evaluation.tool_supports_dry_run:
                    dry_run_args = {**bound_args, "dry_run": True}
                    try:
                        dry_run_preview = redact_secrets(
                            await self._execute_tool(canonical_name, dry_run_args),
                            extra_secrets=extra_secrets,
                        )
                    except Exception as exc:
                        dry_run_preview = json.dumps(
                            {
                                "ok": False,
                                "preview_error": redact_secrets(
                                    str(exc), extra_secrets=extra_secrets
                                ),
                            }
                        )
                else:
                    preview_doc: dict[str, Any] = {
                        "ok": True,
                        "dry_run": True,
                        "external_preview": True,
                        "tool_name": canonical_name,
                        "arguments": safe_bound_args,
                        "reason": evaluation.reason,
                        "message": (
                            "External send/write requires explicit user approval, SHA-256 "
                            "payload binding, and Send PIN verification."
                            if is_tier3
                            else (
                                "External tool does not support dry-run; "
                                "it will execute with these exact arguments only after approval."
                            )
                        ),
                    }
                    if is_tier3 and payload_preview is not None:
                        preview_doc["payload_preview"] = payload_preview
                        preview_doc["payload_sha256"] = payload_sha256
                    dry_run_preview = json.dumps(preview_doc, indent=2)

                audit = self.db.record_audit_event(
                    session_id=session_id,
                    tool_name=canonical_name,
                    arguments=safe_bound_args,
                    policy_tier=tier_label,
                    decision=evaluation.decision.value,
                    dry_run_preview=dry_run_preview,
                    approval_status=ApprovalStatus.PENDING.value,
                    event_scope="agent_chat",
                    action_type=activity_action,
                    target_resource=target_res,
                    model_profile=profile_name,
                )
                approval = self.db.create_approval(
                    audit_id=audit.id,
                    session_id=session_id,
                    tool_name=canonical_name,
                    arguments=bound_args,
                    policy_tier=tier_label,
                    dry_run_preview=dry_run_preview,
                    payload_sha256=payload_sha256,
                    payload_preview=payload_preview,
                    requires_send_pin=is_tier3,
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
                            "requires_send_pin": approval.requires_send_pin,
                            "payload_sha256": approval.payload_sha256,
                            "dry_run_preview": dry_run_preview,
                        }
                    ),
                )
                responded_call_ids.add(tc.id)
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
                        "payload_sha256": approval.payload_sha256,
                        "payload_preview": payload_preview or {},
                        "requires_send_pin": approval.requires_send_pin,
                    },
                )

            if abort_corrupted_detail is not None and not pending_approvals:
                combined_reasoning = "\n\n".join(accumulated_reasoning) or None
                corrupted_msg = self.db.add_message(
                    session_id,
                    "assistant",
                    (
                        f"Stopped before creating an approval request because "
                        f"`{abort_corrupted_tool}` repeatedly received malformed or "
                        f"corrupted arguments: {abort_corrupted_detail}"
                    ),
                    reasoning_content=combined_reasoning,
                    tool_trace=tool_trace or None,
                )
                await _emit(
                    on_event,
                    "assistant_message",
                    {
                        "session_id": session_id,
                        "message_id": corrupted_msg.id,
                        "content": corrupted_msg.content,
                        "reasoning_content": combined_reasoning,
                        "tool_trace": tool_trace,
                    },
                )
                return TurnResult(
                    session_id=session_id,
                    status="completed",
                    assistant_message=corrupted_msg,
                    tool_events=tuple(tool_events),
                    pending_approvals=(),
                    tool_trace=tuple(tool_trace),
                    connector_warnings=tuple(connector_warnings),
                    subagent_batches=tuple(batches_acc),
                )

            if pending_approvals:
                return TurnResult(
                    session_id=session_id,
                    status="awaiting_approval",
                    assistant_message=None,
                    tool_events=tuple(tool_events),
                    pending_approvals=tuple(pending_approvals),
                    tool_trace=tuple(tool_trace),
                    connector_warnings=tuple(connector_warnings),
                    subagent_batches=tuple(batches_acc),
                )

            if doom_stop_info is not None:
                doom_tool, doom_err = doom_stop_info
                combined_reasoning = "\n\n".join(accumulated_reasoning) or None
                turn_duration_ms = max(0, int((time.monotonic() - turn_started_mono) * 1000))
                pause_text = (
                    f"Paused: detected repeated failing tool loop on `{doom_tool}` "
                    f"({doom_err}) with zero workspace progress. "
                    "Send a message to guide the next step."
                )
                pause_msg = self.db.add_message(
                    session_id,
                    "assistant",
                    pause_text,
                    reasoning_content=combined_reasoning,
                    tool_trace=tool_trace or None,
                    stopped=True,
                    duration_ms=turn_duration_ms,
                )
                turn_diff_payload = await self._finalize_turn_diff_summary(
                    session_id=session_id,
                    turn_id=parent_turn_user_message_id or pause_msg.id,
                    message_id=pause_msg.id,
                    turn_file_edits=turn_file_edits,
                    on_event=on_event,
                )
                await _emit(
                    on_event,
                    "run_paused",
                    {
                        "session_id": session_id,
                        "reason": "doom_loop",
                        "tool_name": doom_tool,
                        "error": doom_err,
                        "message": pause_text,
                        "message_id": pause_msg.id,
                        "content": pause_msg.content,
                        "reasoning_content": combined_reasoning,
                        "tool_trace": tool_trace,
                        "duration_ms": turn_duration_ms,
                        "turn_diff_summary": turn_diff_payload,
                    },
                )
                await _emit(
                    on_event,
                    "run_stopped",
                    {
                        "session_id": session_id,
                        "reason": "doom_loop",
                        "message": pause_text,
                        "message_id": pause_msg.id,
                        "content": pause_msg.content,
                        "reasoning_content": combined_reasoning,
                        "tool_trace": tool_trace,
                        "stopped": True,
                    },
                )
                return TurnResult(
                    session_id=session_id,
                    status="paused",
                    pause_reason="doom_loop",
                    assistant_message=pause_msg,
                    tool_events=tuple(tool_events),
                    pending_approvals=(),
                    tool_trace=tuple(tool_trace),
                    connector_warnings=tuple(connector_warnings),
                    subagent_batches=tuple(batches_acc),
                )

            # Mid-run auto-compaction between steps when context approaches model budget.
            if (_step - last_mid_compact_step) >= 2:
                try:
                    all_msgs_now = self.db.get_messages(session_id)
                    comps_now = self.db.list_compactions(session_id)
                    latest_comp_now = comps_now[-1] if comps_now else None
                    est_tokens_now = estimate_effective_context_tokens(
                        all_msgs_now,
                        latest_comp_now,
                        system_prompt_chars=len(self._compose_system_prompt()),
                    )
                    effective_tokens_now = max(raw_prompt_toks, est_tokens_now)
                    ctx_win = max(1024, int(profile.context_window))
                    if (effective_tokens_now / ctx_win) >= auto_compact_threshold:
                        mid_outcome = await self.compact_session_now(
                            session_id,
                            trigger="auto",
                            model_profile=profile_name,
                            reasoning_effort=resolved_effort,
                            preserve_read_files=True,
                            allow_mid_turn=True,
                            mid_turn=True,
                            on_event=on_event,
                        )
                        if mid_outcome.compacted:
                            last_mid_compact_step = _step
                except Exception as exc:  # pragma: no cover - fallback to Stage A pruning
                    logger.warning(
                        "Mid-run auto-compaction failed for session %s at step %d: %s",
                        session_id,
                        _step,
                        exc,
                    )

        combined_reasoning = "\n\n".join(accumulated_reasoning) or None
        turn_duration_ms = max(0, int((time.monotonic() - turn_started_mono) * 1000))
        final_msg = self.db.add_message(
            session_id,
            "assistant",
            "Stopped after reaching the maximum tool-calling step limit.",
            reasoning_content=combined_reasoning,
            tool_trace=tool_trace or None,
            duration_ms=turn_duration_ms,
        )
        turn_diff_payload = await self._finalize_turn_diff_summary(
            session_id=session_id,
            turn_id=parent_turn_user_message_id or final_msg.id,
            message_id=final_msg.id,
            turn_file_edits=turn_file_edits,
            on_event=on_event,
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
                "duration_ms": turn_duration_ms,
                "turn_diff_summary": turn_diff_payload,
            },
        )
        return TurnResult(
            session_id=session_id,
            status="completed",
            assistant_message=final_msg,
            tool_events=tuple(tool_events),
            pending_approvals=(),
            tool_trace=tuple(tool_trace),
            connector_warnings=tuple(connector_warnings),
            subagent_batches=tuple(batches_acc),
        )

    async def _finalize_turn_diff_summary(
        self,
        *,
        session_id: str,
        turn_id: str,
        message_id: str,
        turn_file_edits: dict[str, dict[str, Any]],
        on_event: EventCallback | None,
    ) -> dict[str, Any] | None:
        if not turn_file_edits:
            return None
        from assistant_agent.coding.diff_stats import (
            DEFAULT_MAX_DIFF_PREVIEW_CHARS,
            compute_unified_diff_stats,
        )

        files_payload: list[dict[str, Any]] = []
        for entry in turn_file_edits.values():
            existed_before = bool(entry.get("existed_before"))
            before_text = entry.get("before_text") if existed_before else None
            after_text = entry.get("after_text")
            if existed_before and before_text == after_text:
                continue
            if not existed_before and after_text is None:
                continue
            rel_path = str(entry.get("rel_path") or "")
            diff_preview, adds, dels = compute_unified_diff_stats(
                before_text,
                after_text,
                rel_path,
                max_diff_chars=DEFAULT_MAX_DIFF_PREVIEW_CHARS,
            )
            status_val: Literal["created", "modified", "deleted"] = (
                "created"
                if not existed_before
                else ("deleted" if after_text is None else "modified")
            )
            files_payload.append(
                {
                    "path": str(entry.get("path") or ""),
                    "rel_path": rel_path,
                    "status": status_val,
                    "additions": adds,
                    "deletions": dels,
                    "diff_preview": diff_preview,
                }
            )
        if not files_payload:
            return None
        rec = self.db.save_turn_diff_summary(
            session_id=session_id,
            turn_id=turn_id,
            message_id=message_id,
            files=files_payload,
        )
        await self._emit_with_global(
            on_event,
            "session_changes_updated",
            {
                "session_id": session_id,
                "action": "summary_saved",
                "summary_id": rec.id,
                "unreviewed_count": len(self.db.list_unreviewed_file_changes(session_id)),
            },
        )
        return {
            "id": rec.id,
            "session_id": rec.session_id,
            "message_id": rec.message_id,
            "turn_id": rec.turn_id,
            "total_files": rec.total_files,
            "total_additions": rec.total_additions,
            "total_deletions": rec.total_deletions,
            "files": files_payload,
            "created_at": rec.created_at,
            "expires_at": rec.expires_at,
        }

    def _get_approval_record(self, approval_id: str) -> ApprovalRecord:
        rec = self.db.get_approval(approval_id)
        if rec is None:
            raise KeyError(f"Approval not found: {approval_id!r}")
        return rec

    def _verify_tier3_approval_guards(
        self,
        existing: ApprovalRecord,
        args: dict[str, Any],
        *,
        send_pin: str | None,
        expected_payload_sha256: str | None,
    ) -> None:
        # Layer 1: Kill-Switch Re-Check
        sec = self.db.get_external_send_security()
        if not sec.external_send_enabled:
            self.db.record_audit_event(
                session_id=existing.session_id,
                tool_name="security.external_send_blocked",
                arguments={"approval_id": existing.id, "target_tool": existing.tool_name},
                policy_tier=PolicyTier.TIER_3_EXTERNAL_SEND_WRITE.value,
                decision=PolicyDecision.DENY.value,
                approval_status="denied",
                error_text="External Send kill-switch is OFF",
                event_scope="system_ops",
                action_type="system",
            )
            raise ExternalSendDisabledError(
                "External send/write actions are disabled in Settings "
                "(External Send kill-switch is OFF)."
            )

        # Layer 3: Canonical SHA-256 Payload Binding Check
        recomputed = compute_payload_sha256(existing.tool_name, args)
        stored_sha = existing.payload_sha256 or ""
        stored_ok = bool(stored_sha) and hmac.compare_digest(recomputed, stored_sha)
        client_ok = (
            True
            if expected_payload_sha256 is None
            else hmac.compare_digest(expected_payload_sha256, stored_sha)
        )
        if not (stored_ok and client_ok):
            self.db.record_audit_event(
                session_id=existing.session_id,
                tool_name="security.payload_integrity_failed",
                arguments={
                    "approval_id": existing.id,
                    "target_tool": existing.tool_name,
                    "stored_sha_present": bool(stored_sha),
                    "client_sha_provided": expected_payload_sha256 is not None,
                },
                policy_tier=PolicyTier.TIER_3_EXTERNAL_SEND_WRITE.value,
                decision=PolicyDecision.DENY.value,
                approval_status="denied",
                error_text="Canonical payload SHA-256 integrity mismatch",
                event_scope="system_ops",
                action_type="system",
            )
            raise PayloadIntegrityError(
                "Approval payload SHA-256 integrity check failed; execution blocked."
            )

        # Layer 4: Send PIN Verification + Attempt Lockout
        if sec.is_locked:
            self.db.record_audit_event(
                session_id=existing.session_id,
                tool_name="security.send_pin_locked",
                arguments={
                    "approval_id": existing.id,
                    "target_tool": existing.tool_name,
                    "retry_after_seconds": sec.retry_after_seconds,
                },
                policy_tier=PolicyTier.TIER_3_EXTERNAL_SEND_WRITE.value,
                decision=PolicyDecision.DENY.value,
                approval_status="denied",
                error_text="Send PIN verification is locked",
                event_scope="system_ops",
                action_type="system",
            )
            raise SendPinLockedError(
                f"Send PIN verification is locked for {sec.retry_after_seconds}s.",
                retry_after_seconds=sec.retry_after_seconds,
            )

        stored_hash = self.db.get_send_pin_hash()
        if not sec.pin_configured or not stored_hash:
            raise InvalidSendPinError(
                "A 6+ character Send PIN must be configured in Settings before approving "
                "external sends.",
                code="send_pin_not_configured",
            )

        if not isinstance(send_pin, str) or not send_pin:
            remaining = max(0, MAX_SEND_PIN_ATTEMPTS - sec.failed_pin_attempts)
            raise InvalidSendPinError(
                "Send PIN is required to approve external send/write actions.",
                code="send_pin_required",
                remaining_attempts=remaining,
            )

        if not verify_send_pin(send_pin, stored_hash):
            updated_sec = self.db.record_failed_pin_attempt(
                max_attempts=MAX_SEND_PIN_ATTEMPTS,
                lockout_seconds=SEND_PIN_LOCKOUT_SECONDS,
            )
            self.db.record_audit_event(
                session_id=existing.session_id,
                tool_name="security.send_pin_failed",
                arguments={
                    "approval_id": existing.id,
                    "target_tool": existing.tool_name,
                    "failed_attempts": updated_sec.failed_pin_attempts,
                },
                policy_tier=PolicyTier.TIER_3_EXTERNAL_SEND_WRITE.value,
                decision=PolicyDecision.DENY.value,
                approval_status="denied",
                error_text="Invalid Send PIN",
                event_scope="system_ops",
                action_type="system",
            )
            if updated_sec.is_locked:
                raise SendPinLockedError(
                    f"Too many failed Send PIN attempts. Locked for "
                    f"{updated_sec.retry_after_seconds}s.",
                    retry_after_seconds=updated_sec.retry_after_seconds,
                )
            remaining = max(0, MAX_SEND_PIN_ATTEMPTS - updated_sec.failed_pin_attempts)
            raise InvalidSendPinError(
                f"Invalid Send PIN ({remaining} attempt(s) remaining).",
                remaining_attempts=remaining,
            )

        self.db.reset_failed_pin_attempts()

    async def _resolve_browser_approval(
        self,
        *,
        existing: ApprovalRecord,
        payload_preview: dict[str, Any],
        decision: str,
        approved_by: str,
        on_event: EventCallback | None,
    ) -> ApprovalResolutionResult:
        """Resolve a browser_domain (allow_once/always_allow/block) or browser_action approval."""
        if not self.db.mark_approval_consumed(existing.id):
            raise ApprovalAlreadyConsumedError(
                f"Approval {existing.id!r} has already been consumed; replay rejected."
            )

        preview_kind = str(payload_preview.get("kind") or "browser_domain")
        browser_run_id = payload_preview.get("browser_run_id")
        domain = str(payload_preview.get("domain") or "")
        extra_secrets = self.memory_manager._extra_secrets()
        is_deny = decision in {"block", "denied", "deny", "request_changes"}

        if isinstance(browser_run_id, str) and browser_run_id.strip():
            run_id = browser_run_id.strip()
            target_status = ApprovalStatus.DENIED if is_deny else ApprovalStatus.APPROVED
            resolved = self.db.resolve_approval(
                existing.id,
                target_status,
                resolved_by=f"{approved_by}:{decision}",
            )

            sub_decision: Literal[
                "allow_once",
                "always_allow",
                "block",
                "approved",
                "denied",
            ]
            if decision == "always_allow":
                sub_decision = "always_allow"
            elif decision == "allow_once":
                sub_decision = "allow_once"
            elif decision == "block":
                sub_decision = "block"
            elif is_deny:
                sub_decision = "denied"
            else:
                sub_decision = "allow_once" if preview_kind == "browser_domain" else "approved"

            async def _forward_step(step_payload: dict[str, Any]) -> None:
                await _emit(on_event, "browser_subagent_step", step_payload)

            t0 = time.perf_counter()
            res = await self.browser_service.resume_subagent_after_approval(
                run_id,
                decision=sub_decision,
                on_step=_forward_step if on_event is not None else None,
            )
            elapsed_ms = int((time.perf_counter() - t0) * 1000)

            await self._emit_with_global(
                on_event,
                "approval_resolved",
                {
                    "approval_id": resolved.id,
                    "status": resolved.status.value,
                    "decision": decision,
                    "tool_name": resolved.tool_name,
                    "browser_run_id": run_id,
                },
            )

            if res.status == "awaiting_approval" and res.pending_approval is not None:
                run_state = self.browser_service.get_run(run_id)
                assert run_state is not None
                pause_exc = _BrowserPauseRequired(state=run_state, result=res)
                next_preview, next_args, next_dry = self._build_browser_pause_payload(
                    canonical_name=resolved.tool_name,
                    pause_exc=pause_exc,
                    solo_browser_turn=bool(payload_preview.get("solo_browser_turn")),
                )
                next_audit = self.db.record_audit_event(
                    session_id=resolved.session_id,
                    tool_name=resolved.tool_name,
                    arguments=_redact_audit_value(next_args, extra_secrets),
                    policy_tier=PolicyTier.TIER_1_LOCAL_WRITE.value,
                    decision=PolicyDecision.REQUIRE_APPROVAL.value,
                    dry_run_preview=next_dry,
                    approval_status=ApprovalStatus.PENDING.value,
                    event_scope="agent_chat",
                    action_type="local_write",
                    target_resource=res.pending_approval.domain or res.pending_approval.url or "",
                )
                next_ap = self.db.create_approval(
                    audit_id=next_audit.id,
                    session_id=resolved.session_id,
                    tool_name=resolved.tool_name,
                    arguments=next_args,
                    policy_tier=PolicyTier.TIER_1_LOCAL_WRITE.value,
                    dry_run_preview=next_dry,
                    payload_preview=next_preview,
                    requires_send_pin=False,
                )
                await _emit(
                    on_event,
                    "approval_required",
                    {
                        "approval_id": next_ap.id,
                        "audit_id": next_ap.audit_id,
                        "session_id": resolved.session_id,
                        "tool_name": next_ap.tool_name,
                        "policy_tier": next_ap.policy_tier,
                        "dry_run_preview": next_ap.dry_run_preview,
                        "payload_sha256": next_ap.payload_sha256,
                        "payload_preview": next_preview,
                        "requires_send_pin": False,
                    },
                )
                return ApprovalResolutionResult(
                    approval=resolved,
                    assistant_message=None,
                    result_summary=_truncate_summary(next_dry),
                    duration_ms=elapsed_ms,
                    status="awaiting_approval",
                    pending_approvals=(next_ap,),
                )

            tool_output = redact_secrets(
                json.dumps(
                    {
                        "ok": res.status
                        in {"completed", "checkpoint_reached", "takeover_requested"},
                        "status": res.status,
                        "run_id": res.run_id,
                        "steps_completed": res.steps_completed,
                        "step_limit": res.step_limit,
                        "current_url": res.current_url,
                        "summary": res.summary,
                        "error": res.error,
                    }
                ),
                extra_secrets=extra_secrets,
            )
            summary = _truncate_summary(tool_output)
            self.db.update_audit_result(
                existing.audit_id,
                result_summary=summary,
                error_text=res.error,
                duration_ms=elapsed_ms,
            )

            if existing.subagent_id is not None and existing.batch_id is not None:
                async with self.subagent_executor.get_batch_lock(existing.batch_id):
                    await self.subagent_executor.resume_after_approval(
                        approval=resolved,
                        tool_output=tool_output,
                        result_summary=summary,
                        error_text=res.error,
                        duration_ms=elapsed_ms,
                        on_event=on_event,
                    )
                    return await self._finish_subagent_batch_after_approval(
                        batch_id=existing.batch_id,
                        resolved=resolved,
                        result_summary=summary,
                        error_text=res.error,
                        duration_ms=elapsed_ms,
                        on_event=on_event,
                    )

            assistant_msg: MessageRecord | None = None
            resume_status: Literal["completed", "awaiting_approval"] = "completed"
            resume_pending: tuple[ApprovalRecord, ...] = ()
            resume_trace: tuple[dict[str, Any], ...] = ()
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
                if payload_preview.get("solo_browser_turn"):
                    final_text = redact_secrets(res.summary or "", extra_secrets=extra_secrets)
                    await _emit(
                        on_event,
                        "content_chunk",
                        {"session_id": resolved.session_id, "text": final_text},
                    )
                    assistant_msg = self.db.add_message(
                        resolved.session_id, "assistant", final_text
                    )
                    await _emit(
                        on_event,
                        "assistant_message",
                        {
                            "session_id": resolved.session_id,
                            "message_id": assistant_msg.id,
                            "content": assistant_msg.content,
                            "reasoning_content": None,
                            "tool_trace": [],
                        },
                    )
                else:
                    session = self._get_session(resolved.session_id)
                    user_profile = self.db.get_user_profile()
                    raw_sess_eff = getattr(session, "reasoning_effort", None)
                    sess_eff: ThinkingLevel | None = (
                        raw_sess_eff  # type: ignore[assignment]
                        if raw_sess_eff in {"low", "medium", "high", "xhigh"}
                        else None
                    )
                    profile, resolved_effort = self.resolve_model_profile(
                        session.model_profile,
                        sess_eff,
                        user_default_reasoning_effort=user_profile.get("default_reasoning_effort"),
                    )
                    active_namespaces = self._reconstruct_turn_active_namespaces(
                        resolved.session_id,
                        extra_tool_name=resolved.tool_name,
                    )
                    turn_res = await self._run_turn_loop(
                        session_id=resolved.session_id,
                        profile=profile,
                        profile_name=session.model_profile,
                        resolved_effort=resolved_effort,
                        user_profile=user_profile,
                        clean_attachments=[],
                        multimodal_uris=[],
                        active_namespaces=active_namespaces,
                        turn_memory_context="",
                        turn_skills_context="",
                        turn_workspace_context="",
                        turn_connectors_context="",
                        priority_connectors_block="",
                        connector_warnings=[],
                        tool_events=[],
                        tool_trace=[],
                        pending_approvals=[],
                        accumulated_reasoning=[],
                        sanity_retries_by_tool={},
                        active_batch_calls=[],
                        responded_call_ids=set(),
                        on_event=on_event,
                        ephemeral_step0_user_message=(
                            f"The user resolved browser approval ({decision}) and the browser "
                            "subagent finished. Summarize the outcome concisely."
                        ),
                    )
                    assistant_msg = turn_res.assistant_message
                    resume_status = turn_res.status
                    resume_pending = turn_res.pending_approvals
                    resume_trace = turn_res.tool_trace

            return ApprovalResolutionResult(
                approval=resolved,
                assistant_message=assistant_msg,
                result_summary=summary,
                error_text=res.error,
                duration_ms=elapsed_ms,
                status=resume_status,
                pending_approvals=resume_pending,
                tool_trace=resume_trace,
            )

        # Direct browser tool domain approval (browser.open / browser.read)
        if is_deny:
            if decision == "block" and domain:
                self.browser_service.policy_store.add_blocklist(domain)
            resolved = self.db.resolve_approval(
                existing.id,
                ApprovalStatus.DENIED,
                resolved_by=f"{approved_by}:{decision}",
            )
            deny_msg = (
                f"Blocked domain `{domain}` and cancelled `{resolved.tool_name}`."
                if decision == "block" and domain
                else (
                    f"Browser navigation to `{domain or resolved.tool_name}` "
                    f"was denied by {approved_by}."
                )
            )
            self.db.update_audit_result(existing.audit_id, error_text=deny_msg)
            if resolved.session_id is not None:
                self.db.add_message(resolved.session_id, "assistant", deny_msg)
            await self._emit_with_global(
                on_event,
                "approval_resolved",
                {
                    "approval_id": resolved.id,
                    "status": resolved.status.value,
                    "decision": decision,
                    "tool_name": resolved.tool_name,
                },
            )
            return ApprovalResolutionResult(
                approval=resolved, assistant_message=None, error_text=deny_msg
            )

        if decision == "always_allow" and domain:
            self.browser_service.policy_store.add_allowlist(domain)
        elif domain:
            self.browser_service.allow_domain_for_session(existing.session_id, domain)

        args = json.loads(existing.arguments_json)
        t0 = time.perf_counter()
        result_summary: str | None = None
        error_text: str | None = None
        try:
            raw_output = await self._execute_tool(
                existing.tool_name,
                args,
                session_id=existing.session_id,
                extra_allowed_domains=[domain] if domain else None,
            )
            tool_output = redact_secrets(raw_output, extra_secrets=extra_secrets)
            elapsed_ms = int((time.perf_counter() - t0) * 1000)
            result_summary = _truncate_summary(tool_output)
        except Exception as exc:
            elapsed_ms = int((time.perf_counter() - t0) * 1000)
            error_text = redact_secrets(str(exc), extra_secrets=extra_secrets)
            tool_output = json.dumps({"ok": False, "error": error_text})

        resolved = self.db.resolve_approval(
            existing.id,
            ApprovalStatus.APPROVED,
            resolved_by=f"{approved_by}:{decision}",
        )
        self.db.update_audit_result(
            existing.audit_id,
            result_summary=result_summary,
            error_text=error_text,
            duration_ms=elapsed_ms,
        )
        await self._emit_with_global(
            on_event,
            "approval_resolved",
            {
                "approval_id": resolved.id,
                "status": resolved.status.value,
                "decision": decision,
                "tool_name": resolved.tool_name,
                "result_summary": result_summary,
                "error_text": error_text,
                "duration_ms": elapsed_ms,
            },
        )

        assistant_msg = None
        resume_status = "completed"
        resume_pending = ()
        resume_trace = ()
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
            raw_sess_eff = getattr(session, "reasoning_effort", None)
            sess_eff: ThinkingLevel | None = (
                raw_sess_eff  # type: ignore[assignment]
                if raw_sess_eff in {"low", "medium", "high", "xhigh"}
                else None
            )
            profile, resolved_effort = self.resolve_model_profile(
                session.model_profile,
                sess_eff,
                user_default_reasoning_effort=user_profile.get("default_reasoning_effort"),
            )
            active_namespaces = self._reconstruct_turn_active_namespaces(
                resolved.session_id,
                extra_tool_name=resolved.tool_name,
            )
            turn_res = await self._run_turn_loop(
                session_id=resolved.session_id,
                profile=profile,
                profile_name=session.model_profile,
                resolved_effort=resolved_effort,
                user_profile=user_profile,
                clean_attachments=[],
                multimodal_uris=[],
                active_namespaces=active_namespaces,
                turn_memory_context="",
                turn_skills_context="",
                turn_workspace_context="",
                turn_connectors_context="",
                priority_connectors_block="",
                connector_warnings=[],
                tool_events=[],
                tool_trace=[],
                pending_approvals=[],
                accumulated_reasoning=[],
                sanity_retries_by_tool={},
                active_batch_calls=[],
                responded_call_ids=set(),
                on_event=on_event,
                ephemeral_step0_user_message=(
                    f"The user resolved `{resolved.tool_name}` ({decision}) and it finished. "
                    "Continue or summarize based on the tool result."
                ),
            )
            assistant_msg = turn_res.assistant_message
            resume_status = turn_res.status
            resume_pending = turn_res.pending_approvals
            resume_trace = turn_res.tool_trace

        return ApprovalResolutionResult(
            approval=resolved,
            assistant_message=assistant_msg,
            result_summary=result_summary,
            error_text=error_text,
            duration_ms=elapsed_ms,
            status=resume_status,
            pending_approvals=resume_pending,
            tool_trace=resume_trace,
        )

    async def _resolve_coding_approval(
        self,
        *,
        existing: ApprovalRecord,
        payload_preview: dict[str, Any],
        decision: str,
        approved_by: str,
        on_event: EventCallback | None,
    ) -> ApprovalResolutionResult:
        """Resolve a 4-choice coding approval (allow_once/always_allow/deny_once/block)."""
        if not self.db.mark_approval_consumed(existing.id):
            raise ApprovalAlreadyConsumedError(
                f"Approval {existing.id!r} has already been consumed; replay rejected."
            )

        norm: Literal["allow_once", "always_allow", "deny_once", "block"]
        if decision in {"allow_once", "approved", "approve"}:
            norm = "allow_once"
        elif decision == "always_allow":
            norm = "always_allow"
        elif decision == "block":
            norm = "block"
        else:
            norm = "deny_once"

        preview_kind = str(payload_preview.get("kind") or "coding_command")
        if preview_kind == "coding_network":
            # Hard ceiling: one-shot network approval NEVER mutates global coding_policy.json.
            if norm == "always_allow":
                norm = "allow_once"
            elif norm == "block":
                norm = "deny_once"
        raw_call_id = payload_preview.get("call_id")
        orig_call_id = (
            raw_call_id.strip() if isinstance(raw_call_id, str) and raw_call_id.strip() else None
        )
        args = json.loads(existing.arguments_json)
        cfg = self.coding_policy_store.get()
        suggested = str(payload_preview.get("suggested_pattern") or "").strip()
        cmd_text = str(payload_preview.get("command") or args.get("command") or "")
        approval_sess = self.db.get_session(existing.session_id) if existing.session_id else None
        approval_ws = (
            approval_sess.workspace_path
            if approval_sess is not None and approval_sess.workspace_path
            else None
        )
        cwd_text = str(
            payload_preview.get("cwd") or args.get("cwd") or approval_ws or self.policy._home_dir
        )
        path_text = str(payload_preview.get("path") or args.get("path") or "")
        extra_secrets = self.memory_manager._extra_secrets()
        safe_args = _redact_audit_value(args, extra_secrets)
        trace_call_id = orig_call_id or f"approval:{existing.id}"

        if norm in {"deny_once", "block"}:
            if norm == "block":
                if preview_kind == "coding_command":
                    pat = suggested or cmd_text
                    if pat:
                        self.coding_policy_store.block_command_pattern(pat)
                elif preview_kind == "coding_write" and path_text:
                    cur_prot = list(cfg.protected_directories)
                    resolved_target = str(self._resolve_coding_path(path_text))
                    if resolved_target not in cur_prot:
                        cur_prot.append(resolved_target)
                        self.coding_policy_store.update(
                            confirm_protected_override=True,
                            protected_directories=cur_prot,
                        )
            if preview_kind in {"coding_command", "coding_network"}:
                self._record_coding_history(
                    command=cmd_text,
                    cwd=cwd_text,
                    exit_code=126,
                    duration_ms=0,
                    decision=norm,
                    sandboxed=cfg.sandbox_enabled,
                )
            resolved = self.db.resolve_approval(
                existing.id,
                ApprovalStatus.DENIED,
                resolved_by=f"{approved_by}:{norm}",
            )
            err_msg = (
                f"Blocked by {approved_by} and added to persistent blocklist."
                if norm == "block"
                else f"Denied once by {approved_by}."
            )
            deny_output = json.dumps({"ok": False, "decision": norm, "error": err_msg})
            self.db.update_audit_result(existing.audit_id, error_text=err_msg)
            await self._emit_with_global(
                on_event,
                "approval_resolved",
                {
                    "approval_id": resolved.id,
                    "session_id": resolved.session_id,
                    "call_id": orig_call_id,
                    "status": resolved.status.value,
                    "decision": norm,
                    "ok": False,
                    "tool_name": resolved.tool_name,
                    "arguments": safe_args,
                    "error_text": err_msg,
                },
            )
            await self._emit_with_global(
                on_event,
                "tool_call_finished",
                {
                    "session_id": resolved.session_id,
                    "call_id": trace_call_id,
                    "tool_name": resolved.tool_name,
                    "arguments": safe_args,
                    "output": deny_output,
                    "tier": resolved.policy_tier,
                    "decision": norm,
                    "duration_ms": 0,
                    "status": "failed",
                },
            )
            if resolved.session_id is not None:
                try:
                    wire_name = canonical_to_wire_name(resolved.tool_name)
                except ValueError:
                    wire_name = resolved.tool_name
                updated = bool(
                    orig_call_id
                    and self.db.update_tool_message_content_by_call_id(
                        resolved.session_id,
                        orig_call_id,
                        deny_output,
                    )
                )
                if not updated:
                    self._append_tool_message(
                        resolved.session_id,
                        tool_call_id=f"approval_{resolved.id}",
                        wire_name=wire_name,
                        content=deny_output,
                    )
            if existing.subagent_id is not None and existing.batch_id is not None:
                async with self.subagent_executor.get_batch_lock(existing.batch_id):
                    await self.subagent_executor.finalize_after_denial(
                        approval=resolved,
                        approved_by=f"{approved_by}:{norm}",
                        on_event=on_event,
                    )
                    return await self._finish_subagent_batch_after_approval(
                        batch_id=existing.batch_id,
                        resolved=resolved,
                        result_summary=None,
                        error_text=err_msg,
                        duration_ms=0,
                        on_event=on_event,
                    )
            return ApprovalResolutionResult(
                approval=resolved,
                assistant_message=None,
                error_text=err_msg,
            )

        # allow_once / always_allow
        if norm == "always_allow":
            if preview_kind == "coding_command":
                pat = suggested or cmd_text
                if pat:
                    self.coding_policy_store.allow_command_pattern(pat)
            elif preview_kind == "coding_write" and path_text:
                parent_dir = str(self._resolve_coding_path(path_text).parent)
                self.coding_policy_store.add_allowed_directory(parent_dir)

        exec_args = self._normalize_local_tool_args(
            existing.tool_name,
            args,
            session_id=existing.session_id,
        )
        if preview_kind == "coding_network":
            exec_args["allow_network"] = True
            exec_args["_approved_once"] = True
        elif norm == "allow_once":
            exec_args["_approved_once"] = True

        t0 = time.perf_counter()
        result_summary: str | None = None
        error_text: str | None = None
        raw_parent_user_id = payload_preview.get("parent_turn_user_message_id")
        parent_user_msg_id = (
            raw_parent_user_id.strip()
            if isinstance(raw_parent_user_id, str) and raw_parent_user_id.strip()
            else None
        )
        try:
            raw_output = await self._execute_coding_tool_tracked(
                existing.tool_name,
                exec_args,
                session_id=existing.session_id,
                run_id=parent_user_msg_id or existing.id,
                decision_label=norm,
                on_event=on_event,
            )
            tool_output = redact_secrets(raw_output, extra_secrets=extra_secrets)
            elapsed_ms = int((time.perf_counter() - t0) * 1000)
            result_summary = _truncate_summary(tool_output)
        except Exception as exc:
            elapsed_ms = int((time.perf_counter() - t0) * 1000)
            error_text = redact_secrets(str(exc), extra_secrets=extra_secrets)
            tool_output = json.dumps({"ok": False, "error": error_text})

        parsed_out: Any = None
        try:
            parsed_out = json.loads(tool_output)
        except ValueError:
            parsed_out = None
        exit_code: int | None = (
            parsed_out.get("exit_code")
            if isinstance(parsed_out, dict) and isinstance(parsed_out.get("exit_code"), int)
            else None
        )
        is_ok = error_text is None and (
            not isinstance(parsed_out, dict)
            or (parsed_out.get("ok") is not False and (exit_code is None or exit_code == 0))
        )
        tool_status = "completed" if is_ok else "failed"

        resolved = self.db.resolve_approval(
            existing.id,
            ApprovalStatus.APPROVED,
            resolved_by=f"{approved_by}:{norm}",
        )
        self.db.update_audit_result(
            existing.audit_id,
            result_summary=result_summary,
            error_text=error_text,
            duration_ms=elapsed_ms,
        )
        if resolved.session_id is not None:
            try:
                wire_name = canonical_to_wire_name(resolved.tool_name)
            except ValueError:
                wire_name = resolved.tool_name
            updated = bool(
                orig_call_id
                and self.db.update_tool_message_content_by_call_id(
                    resolved.session_id,
                    orig_call_id,
                    tool_output,
                )
            )
            if not updated:
                self._append_tool_message(
                    resolved.session_id,
                    tool_call_id=f"approval_{resolved.id}",
                    wire_name=wire_name,
                    content=tool_output,
                )
        await self._emit_with_global(
            on_event,
            "approval_resolved",
            {
                "approval_id": resolved.id,
                "session_id": resolved.session_id,
                "call_id": orig_call_id,
                "status": resolved.status.value,
                "decision": norm,
                "ok": is_ok,
                "exit_code": exit_code,
                "tool_name": resolved.tool_name,
                "arguments": safe_args,
                "result_summary": result_summary,
                "error_text": error_text,
                "duration_ms": elapsed_ms,
            },
        )
        await self._emit_with_global(
            on_event,
            "tool_call_finished",
            {
                "session_id": resolved.session_id,
                "call_id": trace_call_id,
                "tool_name": resolved.tool_name,
                "arguments": safe_args,
                "output": result_summary or tool_output,
                "tier": resolved.policy_tier,
                "decision": norm,
                "duration_ms": elapsed_ms,
                "status": tool_status,
            },
        )

        if existing.subagent_id is not None and existing.batch_id is not None:
            async with self.subagent_executor.get_batch_lock(existing.batch_id):
                await self.subagent_executor.resume_after_approval(
                    approval=resolved,
                    tool_output=tool_output,
                    result_summary=result_summary,
                    error_text=error_text,
                    duration_ms=elapsed_ms,
                    on_event=on_event,
                )
                return await self._finish_subagent_batch_after_approval(
                    batch_id=existing.batch_id,
                    resolved=resolved,
                    result_summary=result_summary,
                    error_text=error_text,
                    duration_ms=elapsed_ms,
                    on_event=on_event,
                )

        assistant_msg: MessageRecord | None = None
        resume_status: Literal["completed", "awaiting_approval"] = "completed"
        resume_pending: tuple[ApprovalRecord, ...] = ()
        resume_trace: tuple[dict[str, Any], ...] = ()
        if resolved.session_id is not None:
            remaining_pending = self.db.list_pending_approvals(session_id=resolved.session_id)
            if remaining_pending:
                return ApprovalResolutionResult(
                    approval=resolved,
                    assistant_message=None,
                    result_summary=result_summary,
                    error_text=error_text,
                    duration_ms=elapsed_ms,
                    status="awaiting_approval",
                    pending_approvals=tuple(remaining_pending),
                )
            session = self._get_session(resolved.session_id)
            user_profile = self.db.get_user_profile()
            raw_saved_model = payload_preview.get("model_profile")
            if isinstance(raw_saved_model, str) and raw_saved_model.strip():
                resume_model_id = raw_saved_model.strip()
            elif session.last_model_id and not is_web_llm_model_id(session.last_model_id):
                resume_model_id = session.last_model_id
            else:
                resume_model_id = session.model_profile
            raw_effort = payload_preview.get("reasoning_effort") or getattr(
                session, "reasoning_effort", None
            )
            saved_effort: ThinkingLevel | None = (
                raw_effort.strip()  # type: ignore[assignment]
                if isinstance(raw_effort, str) and raw_effort.strip()
                else None
            )
            profile, resolved_effort = self.resolve_model_profile(
                resume_model_id,
                reasoning_effort=saved_effort,
                user_default_reasoning_effort=user_profile.get("default_reasoning_effort"),
            )
            session_mode = getattr(session, "mode", "solo")
            active_namespaces = self._reconstruct_turn_active_namespaces(
                resolved.session_id,
                extra_tool_name=resolved.tool_name,
                include_subagent=(session_mode == "orchestrator"),
            )
            resume_merged_view = self._resolve_session_workspace_context(resolved.session_id)
            turn_skills_context = self._build_active_skills_context(
                session,
                merged_view=resume_merged_view,
            )
            turn_workspace_context = self._build_workspace_context(
                resolved.session_id,
                supports_vision=profile.supports_vision,
            )
            await _emit(
                on_event,
                "turn_started",
                {
                    "session_id": resolved.session_id,
                    "model_profile": resume_model_id,
                    "reasoning_effort": resolved_effort,
                    "mode": session_mode,
                },
            )
            turn_res = await self._run_turn_loop(
                session_id=resolved.session_id,
                mode=session_mode,
                parent_turn_user_message_id=parent_user_msg_id,
                profile=profile,
                profile_name=resume_model_id,
                resolved_effort=resolved_effort,
                user_profile=user_profile,
                clean_attachments=[],
                multimodal_uris=[],
                active_namespaces=active_namespaces,
                turn_memory_context="",
                turn_skills_context=turn_skills_context,
                turn_workspace_context=turn_workspace_context,
                turn_connectors_context="",
                priority_connectors_block="",
                connector_warnings=[],
                tool_events=[],
                tool_trace=[],
                pending_approvals=[],
                accumulated_reasoning=[],
                sanity_retries_by_tool={},
                active_batch_calls=[],
                responded_call_ids=set(),
                on_event=on_event,
                ephemeral_step0_user_message=(
                    f"The user approved `{resolved.tool_name}` ({norm}) and it finished "
                    "executing. Continue the task if more tool calls are needed, or "
                    "summarize the execution outcome clearly based on the tool result."
                ),
            )
            assistant_msg = turn_res.assistant_message
            resume_status = turn_res.status
            resume_pending = turn_res.pending_approvals
            resume_trace = turn_res.tool_trace
        return ApprovalResolutionResult(
            approval=resolved,
            assistant_message=assistant_msg,
            result_summary=result_summary,
            error_text=error_text,
            duration_ms=elapsed_ms,
            status=resume_status,
            pending_approvals=resume_pending,
            tool_trace=resume_trace,
        )

    async def resolve_approval(
        self,
        approval_id: str,
        decision: Literal[
            "approved",
            "denied",
            "approve",
            "deny",
            "request_changes",
            "allow_once",
            "always_allow",
            "deny_once",
            "block",
        ],
        *,
        approved_by: str = "user",
        send_pin: str | None = None,
        expected_payload_sha256: str | None = None,
        feedback: str | None = None,
        on_event: EventCallback | None = None,
    ) -> ApprovalResolutionResult:
        """Resolve a pending approval and execute with dry_run=False if approved."""
        if decision not in {
            "approved",
            "denied",
            "approve",
            "deny",
            "request_changes",
            "allow_once",
            "always_allow",
            "deny_once",
            "block",
        }:
            raise ValueError(f"Unsupported approval decision: {decision!r}")

        existing = self._get_approval_record(approval_id)
        # Layer 2: Single-Use Replay Guard
        if existing.consumed_at is not None:
            raise ApprovalAlreadyConsumedError(
                f"Approval {approval_id!r} has already been consumed; replay rejected."
            )
        if existing.status is not ApprovalStatus.PENDING:
            raise ValueError(
                f"Approval {approval_id!r} is already {existing.status.value!r}; cannot be resolved"
            )

        try:
            payload_preview = json.loads(existing.payload_preview_json or "{}")
        except ValueError:
            payload_preview = {}
        preview_kind = payload_preview.get("kind") if isinstance(payload_preview, dict) else None
        if preview_kind in {"coding_command", "coding_write", "coding_network"}:
            return await self._resolve_coding_approval(
                existing=existing,
                payload_preview=payload_preview,
                decision=decision,
                approved_by=approved_by,
                on_event=on_event,
            )
        if (
            decision in {"allow_once", "always_allow", "deny_once", "block"}
            and preview_kind != "browser_domain"
        ):
            raise ValueError(
                f"Decision {decision!r} is only valid for browser_domain or coding approvals"
            )
        if preview_kind in {"browser_domain", "browser_action"}:
            return await self._resolve_browser_approval(
                existing=existing,
                payload_preview=payload_preview,
                decision=decision,
                approved_by=approved_by,
                on_event=on_event,
            )

        norm_decision: Literal["approved", "denied", "request_changes"]
        if decision in {"approved", "approve"}:
            norm_decision = "approved"
        elif decision in {"denied", "deny"}:
            norm_decision = "denied"
        else:
            norm_decision = "request_changes"

        if existing.subagent_id is not None and existing.batch_id is not None:
            return await self._resolve_subagent_approval(
                existing=existing,
                decision=norm_decision,
                approved_by=approved_by,
                send_pin=send_pin,
                expected_payload_sha256=expected_payload_sha256,
                feedback=feedback,
                on_event=on_event,
            )

        if norm_decision == "denied":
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
            await self._emit_with_global(
                on_event,
                "approval_resolved",
                {
                    "approval_id": resolved.id,
                    "session_id": resolved.session_id,
                    "status": resolved.status.value,
                    "tool_name": resolved.tool_name,
                },
            )
            return ApprovalResolutionResult(approval=resolved, assistant_message=None)

        if norm_decision == "request_changes":
            clean_fb = (feedback or "").strip() or "Please revise the proposed action."
            resolved = self.db.resolve_approval(
                approval_id,
                ApprovalStatus.DENIED,
                resolved_by=f"{approved_by}:request_changes",
            )
            self.db.update_audit_result(
                existing.audit_id,
                error_text=f"Changes requested by {approved_by}: {clean_fb}",
            )
            await self._emit_with_global(
                on_event,
                "approval_resolved",
                {
                    "approval_id": resolved.id,
                    "status": resolved.status.value,
                    "decision": "request_changes",
                    "feedback": clean_fb,
                    "tool_name": resolved.tool_name,
                },
            )
            if existing.subagent_id is not None and existing.batch_id is not None:
                async with self.subagent_executor.get_batch_lock(existing.batch_id):
                    await self.subagent_executor.resume_with_changes(
                        approval=resolved,
                        feedback=clean_fb,
                        on_event=on_event,
                    )
                    return await self._finish_subagent_batch_after_approval(
                        batch_id=existing.batch_id,
                        resolved=resolved,
                        result_summary=None,
                        error_text=f"Changes requested by {approved_by}: {clean_fb}",
                        duration_ms=0,
                        on_event=on_event,
                    )

            assistant_msg: MessageRecord | None = None
            resume_status: Literal["completed", "awaiting_approval"] = "completed"
            resume_pending: tuple[ApprovalRecord, ...] = ()
            resume_trace: tuple[dict[str, Any], ...] = ()
            if resolved.session_id is not None:
                try:
                    wire_name = canonical_to_wire_name(resolved.tool_name)
                except ValueError:
                    wire_name = resolved.tool_name
                self._append_tool_message(
                    resolved.session_id,
                    tool_call_id=f"approval_{resolved.id}",
                    wire_name=wire_name,
                    content=json.dumps(
                        {
                            "ok": False,
                            "changes_requested": True,
                            "feedback": clean_fb,
                        }
                    ),
                )
                session = self._get_session(resolved.session_id)
                user_profile = self.db.get_user_profile()
                profile, resolved_effort = self.resolve_model_profile(
                    session.model_profile,
                    user_default_reasoning_effort=user_profile.get("default_reasoning_effort"),
                )
                active_namespaces = self._reconstruct_turn_active_namespaces(
                    resolved.session_id,
                    extra_tool_name=resolved.tool_name,
                    include_subagent=(getattr(session, "mode", "solo") == "orchestrator"),
                )
                turn_res = await self._run_turn_loop(
                    session_id=resolved.session_id,
                    mode=getattr(session, "mode", "solo"),
                    profile=profile,
                    profile_name=session.model_profile,
                    resolved_effort=resolved_effort,
                    user_profile=user_profile,
                    clean_attachments=[],
                    multimodal_uris=[],
                    active_namespaces=active_namespaces,
                    turn_memory_context="",
                    turn_skills_context="",
                    turn_workspace_context="",
                    turn_connectors_context="",
                    priority_connectors_block="",
                    connector_warnings=[],
                    tool_events=[],
                    tool_trace=[],
                    pending_approvals=[],
                    accumulated_reasoning=[],
                    sanity_retries_by_tool={},
                    active_batch_calls=[],
                    responded_call_ids=set(),
                    on_event=on_event,
                    ephemeral_step0_user_message=(
                        f"The user requested changes to `{resolved.tool_name}`: {clean_fb}. "
                        "Revise your proposed action accordingly."
                    ),
                )
                assistant_msg = turn_res.assistant_message
                resume_status = turn_res.status
                resume_pending = turn_res.pending_approvals
                resume_trace = turn_res.tool_trace
            return ApprovalResolutionResult(
                approval=resolved,
                assistant_message=assistant_msg,
                status=resume_status,
                pending_approvals=resume_pending,
                tool_trace=resume_trace,
            )

        args = json.loads(existing.arguments_json)
        is_tier3 = bool(
            existing.requires_send_pin
            or existing.policy_tier == PolicyTier.TIER_3_EXTERNAL_SEND_WRITE.value
        )
        if is_tier3:
            self._verify_tier3_approval_guards(
                existing,
                args,
                send_pin=send_pin,
                expected_payload_sha256=expected_payload_sha256,
            )

        evaluation = self._evaluate_policy(existing.tool_name, args)
        if evaluation.decision is PolicyDecision.DENY:
            if is_tier3 and evaluation.tier is PolicyTier.TIER_3_EXTERNAL_SEND_WRITE:
                raise ExternalSendDisabledError(evaluation.reason)
            resolved = self.db.resolve_approval(
                approval_id,
                ApprovalStatus.DENIED,
                resolved_by="policy",
            )
            self.db.update_audit_result(existing.audit_id, error_text=evaluation.reason)
            raise ValueError(f"Policy denied approved execution: {evaluation.reason}")

        _, _, account_guard_err, guard_provider = self._precheck_external_write_account(
            existing.tool_name, args
        )
        if account_guard_err is not None:
            resolved = self.db.resolve_approval(
                approval_id,
                ApprovalStatus.DENIED,
                resolved_by="policy",
            )
            self.db.update_audit_result(existing.audit_id, error_text=account_guard_err)
            raise ValueError(
                f"{guard_provider or 'External'} account guard denied approved execution: "
                f"{account_guard_err}"
            )

        # Atomically claim single-use consumption BEFORE tool execution.
        if not self.db.mark_approval_consumed(approval_id):
            raise ApprovalAlreadyConsumedError(
                f"Approval {approval_id!r} has already been consumed; replay rejected."
            )

        extra_secrets = self.memory_manager._extra_secrets()
        exec_args = {**args, "dry_run": False} if evaluation.tool_supports_dry_run else dict(args)
        t0 = time.perf_counter()
        result_summary: str | None = None
        error_text: str | None = None
        try:
            raw_output = await self._execute_tool(existing.tool_name, exec_args)
            tool_output = redact_secrets(raw_output, extra_secrets=extra_secrets)
            elapsed_ms = int((time.perf_counter() - t0) * 1000)
            result_summary = _truncate_summary(tool_output)
        except Exception as exc:
            elapsed_ms = int((time.perf_counter() - t0) * 1000)
            error_text = redact_secrets(str(exc), extra_secrets=extra_secrets)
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

        await self._emit_with_global(
            on_event,
            "approval_resolved",
            {
                "approval_id": resolved.id,
                "session_id": resolved.session_id,
                "status": resolved.status.value,
                "tool_name": resolved.tool_name,
                "result_summary": result_summary,
                "error_text": error_text,
                "duration_ms": elapsed_ms,
            },
        )

        if existing.subagent_id is not None and existing.batch_id is not None:
            async with self.subagent_executor.get_batch_lock(existing.batch_id):
                await self.subagent_executor.resume_after_approval(
                    approval=resolved,
                    tool_output=tool_output,
                    result_summary=result_summary,
                    error_text=error_text,
                    duration_ms=elapsed_ms,
                    on_event=on_event,
                )
                return await self._finish_subagent_batch_after_approval(
                    batch_id=existing.batch_id,
                    resolved=resolved,
                    result_summary=result_summary,
                    error_text=error_text,
                    duration_ms=elapsed_ms,
                    on_event=on_event,
                )

        assistant_msg: MessageRecord | None = None
        resume_status: Literal["completed", "awaiting_approval"] = "completed"
        resume_pending: tuple[ApprovalRecord, ...] = ()
        resume_trace: tuple[dict[str, Any], ...] = ()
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
            raw_sess_eff = getattr(session, "reasoning_effort", None)
            sess_eff: ThinkingLevel | None = (
                raw_sess_eff  # type: ignore[assignment]
                if raw_sess_eff in {"low", "medium", "high", "xhigh"}
                else None
            )
            profile, resolved_effort = self.resolve_model_profile(
                session.model_profile,
                sess_eff,
                user_default_reasoning_effort=user_profile.get("default_reasoning_effort"),
            )
            active_namespaces = self._reconstruct_turn_active_namespaces(
                resolved.session_id,
                extra_tool_name=resolved.tool_name,
            )
            turn_res = await self._run_turn_loop(
                session_id=resolved.session_id,
                profile=profile,
                profile_name=session.model_profile,
                resolved_effort=resolved_effort,
                user_profile=user_profile,
                clean_attachments=[],
                multimodal_uris=[],
                active_namespaces=active_namespaces,
                turn_memory_context="",
                turn_skills_context="",
                turn_workspace_context="",
                turn_connectors_context="",
                priority_connectors_block="",
                connector_warnings=[],
                tool_events=[],
                tool_trace=[],
                pending_approvals=[],
                accumulated_reasoning=[],
                sanity_retries_by_tool={},
                active_batch_calls=[],
                responded_call_ids=set(),
                on_event=on_event,
                ephemeral_step0_user_message=(
                    f"The user approved `{resolved.tool_name}` and it finished executing. "
                    "Continue the task if more tool calls are needed, or summarize the "
                    "execution outcome clearly based on the tool result."
                ),
            )
            assistant_msg = turn_res.assistant_message
            resume_status = turn_res.status
            resume_pending = turn_res.pending_approvals
            resume_trace = turn_res.tool_trace

        return ApprovalResolutionResult(
            approval=resolved,
            assistant_message=assistant_msg,
            result_summary=result_summary,
            error_text=error_text,
            duration_ms=elapsed_ms,
            status=resume_status,
            pending_approvals=resume_pending,
            tool_trace=resume_trace,
        )

    async def _finish_subagent_batch_after_approval(
        self,
        *,
        batch_id: str,
        resolved: ApprovalRecord,
        result_summary: str | None,
        error_text: str | None,
        duration_ms: int | None,
        on_event: EventCallback | None,
    ) -> ApprovalResolutionResult:
        """Run the subagent batch barrier check and resume the coordinator when ready."""
        from .subagents import build_batch_combined_output

        pending_for_batch = self.db.list_pending_approvals_for_batch(batch_id)
        runs = self.db.list_subagent_runs(batch_id)
        remaining = len(pending_for_batch)
        if remaining > 0 or any(
            r.status in {"awaiting_approval", "running", "queued"} for r in runs
        ):
            batch = self.db.update_subagent_batch_status(batch_id, "awaiting_approval")
            return ApprovalResolutionResult(
                approval=resolved,
                assistant_message=None,
                result_summary=result_summary,
                error_text=error_text,
                duration_ms=duration_ms,
                status="awaiting_approval",
                pending_approvals=tuple(pending_for_batch),
                batch_id=batch.id,
                batch_status=batch.status,
                batch_remaining_approvals=remaining,
                subagent_batches=((batch, tuple(runs)),),
            )

        batch = self.db.update_subagent_batch_status(batch_id, "completed")
        await _emit(
            on_event,
            "subagent_batch_completed",
            {
                "session_id": batch.session_id,
                "batch_id": batch.id,
                "status": "completed",
            },
        )
        extra_secrets = self.memory_manager._extra_secrets()
        combined_json = build_batch_combined_output(batch, runs, extra_secrets=extra_secrets)
        self.db.update_tool_message_content_by_call_id(
            batch.session_id,
            batch.coordinator_tool_call_id,
            combined_json,
        )

        session = self._get_session(batch.session_id)
        user_profile = self.db.get_user_profile()
        coord_profile_name = batch.coordinator_model_profile or session.model_profile
        raw_sess_eff = getattr(session, "reasoning_effort", None)
        sess_eff: ThinkingLevel | None = (
            raw_sess_eff  # type: ignore[assignment]
            if raw_sess_eff in {"low", "medium", "high", "xhigh"}
            else None
        )
        profile, resolved_effort = self.resolve_model_profile(
            coord_profile_name,
            sess_eff,
            user_default_reasoning_effort=user_profile.get("default_reasoning_effort"),
        )
        active_namespaces = self._reconstruct_turn_active_namespaces(
            batch.session_id,
            include_subagent=True,
        )
        turn_res = await self._run_turn_loop(
            session_id=batch.session_id,
            mode="orchestrator",
            parent_turn_user_message_id=batch.parent_turn_user_message_id,
            turn_batches=[(batch, tuple(runs))],
            profile=profile,
            profile_name=coord_profile_name,
            resolved_effort=resolved_effort,
            session_reasoning_effort=sess_eff,
            user_profile=user_profile,
            clean_attachments=[],
            multimodal_uris=[],
            active_namespaces=active_namespaces,
            turn_memory_context="",
            turn_skills_context="",
            turn_workspace_context="",
            turn_connectors_context="",
            priority_connectors_block="",
            connector_warnings=[],
            tool_events=[],
            tool_trace=[],
            pending_approvals=[],
            accumulated_reasoning=[],
            sanity_retries_by_tool={},
            active_batch_calls=[],
            responded_call_ids=set(),
            on_event=on_event,
            ephemeral_step0_user_message=(
                "All delegated subagent tasks in the batch have now completed. "
                "Synthesize their outcomes into a clear, concise final response."
            ),
        )
        return ApprovalResolutionResult(
            approval=resolved,
            assistant_message=turn_res.assistant_message,
            result_summary=result_summary,
            error_text=error_text,
            duration_ms=duration_ms,
            status=turn_res.status,
            pending_approvals=turn_res.pending_approvals,
            tool_trace=turn_res.tool_trace,
            batch_id=batch.id,
            batch_status=batch.status,
            batch_remaining_approvals=0,
            subagent_batches=turn_res.subagent_batches,
        )

    async def _resolve_subagent_approval(
        self,
        *,
        existing: ApprovalRecord,
        decision: Literal["approved", "denied", "request_changes"],
        approved_by: str,
        send_pin: str | None,
        expected_payload_sha256: str | None,
        feedback: str | None,
        on_event: EventCallback | None,
    ) -> ApprovalResolutionResult:
        """Surgical partial resolution for one subagent's pending approval inside a batch."""
        assert existing.batch_id is not None
        assert existing.subagent_id is not None
        batch_id = existing.batch_id

        async with self.subagent_executor.get_batch_lock(batch_id):
            result_summary: str | None = None
            error_text: str | None = None
            elapsed_ms: int | None = None

            if decision == "denied":
                resolved = self.db.resolve_approval(
                    existing.id,
                    ApprovalStatus.DENIED,
                    resolved_by=approved_by,
                )
                self.db.update_audit_result(
                    existing.audit_id,
                    error_text=f"Denied by {approved_by}.",
                )
                await self._emit_with_global(
                    on_event,
                    "approval_resolved",
                    {
                        "approval_id": resolved.id,
                        "status": resolved.status.value,
                        "tool_name": resolved.tool_name,
                        "batch_id": batch_id,
                        "subagent_id": existing.subagent_id,
                    },
                )
                await self.subagent_executor.finalize_after_denial(
                    approval=resolved,
                    approved_by=approved_by,
                    on_event=on_event,
                )
            elif decision == "request_changes":
                clean_fb = (feedback or "").strip() or "Please revise the proposed action."
                resolved = self.db.resolve_approval(
                    existing.id,
                    ApprovalStatus.DENIED,
                    resolved_by=f"{approved_by}:request_changes",
                )
                self.db.update_audit_result(
                    existing.audit_id,
                    error_text=f"Changes requested by {approved_by}: {clean_fb}",
                )
                await self._emit_with_global(
                    on_event,
                    "approval_resolved",
                    {
                        "approval_id": resolved.id,
                        "status": resolved.status.value,
                        "decision": "request_changes",
                        "feedback": clean_fb,
                        "tool_name": resolved.tool_name,
                        "batch_id": batch_id,
                        "subagent_id": existing.subagent_id,
                    },
                )
                await self.subagent_executor.resume_with_changes(
                    approval=resolved,
                    feedback=clean_fb,
                    on_event=on_event,
                )
            else:
                args = json.loads(existing.arguments_json)
                is_tier3 = bool(
                    existing.requires_send_pin
                    or existing.policy_tier == PolicyTier.TIER_3_EXTERNAL_SEND_WRITE.value
                )
                if is_tier3:
                    self._verify_tier3_approval_guards(
                        existing,
                        args,
                        send_pin=send_pin,
                        expected_payload_sha256=expected_payload_sha256,
                    )
                evaluation = self._evaluate_policy(existing.tool_name, args)
                if evaluation.decision is PolicyDecision.DENY:
                    if is_tier3 and evaluation.tier is PolicyTier.TIER_3_EXTERNAL_SEND_WRITE:
                        raise ExternalSendDisabledError(evaluation.reason)
                    self.db.resolve_approval(
                        existing.id,
                        ApprovalStatus.DENIED,
                        resolved_by="policy",
                    )
                    self.db.update_audit_result(existing.audit_id, error_text=evaluation.reason)
                    raise ValueError(f"Policy denied approved execution: {evaluation.reason}")

                _, _, account_guard_err, guard_provider = self._precheck_external_write_account(
                    existing.tool_name, args
                )
                if account_guard_err is not None:
                    self.db.resolve_approval(
                        existing.id,
                        ApprovalStatus.DENIED,
                        resolved_by="policy",
                    )
                    self.db.update_audit_result(existing.audit_id, error_text=account_guard_err)
                    raise ValueError(
                        f"{guard_provider or 'External'} account guard denied approved "
                        f"execution: {account_guard_err}"
                    )

                if not self.db.mark_approval_consumed(existing.id):
                    raise ApprovalAlreadyConsumedError(
                        f"Approval {existing.id!r} has already been consumed; replay rejected."
                    )

                extra_secrets = self.memory_manager._extra_secrets()
                exec_args = (
                    {**args, "dry_run": False} if evaluation.tool_supports_dry_run else dict(args)
                )
                t0 = time.perf_counter()
                try:
                    raw_output = await self._execute_tool(existing.tool_name, exec_args)
                    tool_output = redact_secrets(raw_output, extra_secrets=extra_secrets)
                    elapsed_ms = int((time.perf_counter() - t0) * 1000)
                    result_summary = _truncate_summary(tool_output)
                except Exception as exc:
                    elapsed_ms = int((time.perf_counter() - t0) * 1000)
                    error_text = redact_secrets(str(exc), extra_secrets=extra_secrets)
                    tool_output = json.dumps({"ok": False, "error": error_text})

                resolved = self.db.resolve_approval(
                    existing.id,
                    ApprovalStatus.APPROVED,
                    resolved_by=approved_by,
                )
                self.db.update_audit_result(
                    existing.audit_id,
                    result_summary=result_summary,
                    error_text=error_text,
                    duration_ms=elapsed_ms,
                )
                await self._emit_with_global(
                    on_event,
                    "approval_resolved",
                    {
                        "approval_id": resolved.id,
                        "status": resolved.status.value,
                        "tool_name": resolved.tool_name,
                        "result_summary": result_summary,
                        "error_text": error_text,
                        "duration_ms": elapsed_ms,
                        "batch_id": batch_id,
                        "subagent_id": existing.subagent_id,
                    },
                )
                await self.subagent_executor.resume_after_approval(
                    approval=resolved,
                    tool_output=tool_output,
                    result_summary=result_summary,
                    error_text=error_text,
                    duration_ms=elapsed_ms,
                    on_event=on_event,
                )

            # Batch Barrier Check
            return await self._finish_subagent_batch_after_approval(
                batch_id=batch_id,
                resolved=resolved,
                result_summary=result_summary,
                error_text=error_text,
                duration_ms=elapsed_ms,
                on_event=on_event,
            )
