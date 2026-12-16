"""Deterministic activity classification and DLP-scrubbed target extraction."""

from __future__ import annotations

import fnmatch
import json
from collections.abc import Mapping, Sequence
from typing import Any, Literal

from assistant_agent.memory.dlp import redact_secrets

EventScope = Literal["agent_chat", "system_ops"]
ActionType = Literal["read", "local_write", "external_send", "privileged", "system"]

MAX_TARGET_RESOURCE_CHARS = 240

_SYSTEM_OPS_PREFIXES: tuple[str, ...] = (
    "ops.",
    "workspace.",
    "session.",
    "settings.",
    "profile.",
    "backup.",
    "cleanup.",
    "system.",
)

_SYSTEM_OPS_EXACT_TOOLS: frozenset[str] = frozenset(
    {
        "skills.create",
        "skills.update",
        "skills.delete",
        "skills.toggle",
        "skills.reload",
        "data.upload",
        "data.delete",
        "data.reindex",
    }
)

_SYSTEM_EVENT_TYPES: frozenset[str] = frozenset(
    {
        "system",
        "system_op",
        "system_ops",
        "maintenance",
        "ops",
    }
)

_EXTERNAL_SEND_PATTERNS: tuple[str, ...] = (
    "*.send_*",
    "*.send",
    "*.post_*",
    "*.post",
    "*.publish_*",
    "*.publish",
    "*.submit_*",
    "*.submit",
    "browser.browser_submit*",
    "google.*write*",
    "google.*send*",
    "google.*create_event*",
    "google.*update_event*",
    "google.*delete_event*",
    "github.*create_*",
    "github.*merge_*",
    "github.*comment*",
    "github.*push*",
    "github.*close_*",
    "mail.*send*",
    "email.*send*",
    "slack.*send*",
    "slack.*post*",
)

_PRIVILEGED_EXACT_TOOLS: frozenset[str] = frozenset(
    {
        "fedora_sys.systemd_system_action",
        "fedora_sys.dnf_install_upgrade",
    }
)

_NON_PRIVILEGED_FEDORA_TOOLS: frozenset[str] = frozenset(
    {
        "fedora_sys.dnf_check_update",
        "fedora_sys.systemd_status",
        "fedora_sys.systemd_user_action",
    }
)

_LOCAL_WRITE_EXACT_TOOLS: frozenset[str] = frozenset(
    {
        "memory.save",
        "memory.update",
        "memory.delete",
        "memory.forget",
        "files_rag.write_or_edit_file",
        "files_rag.organize_directory",
        "files_rag.workspace_discard_or_restore",
        "dev_ops.git_commit",
        "dev_ops.podman_container_action",
        "dev_ops.podman_sandbox_run",
        "fedora_sys.systemd_user_action",
        "kde_wayland.clipboard_write",
        "kde_wayland.audio_set_control",
        "kde_wayland.power_profile_set",
        "browser.browser_click",
        "browser.browser_type",
        "browser.browser_fill_form",
        "browser.browser_press_key",
        "browser.browser_select_option",
        "browser.browser_hover",
        "browser.browser_drag",
        "browser.browser_drop",
        "browser.browser_handle_dialog",
    }
)

_LOCAL_WRITE_PATTERNS: tuple[str, ...] = (
    "files_rag.write_*",
    "files_rag.edit_*",
    "files_rag.delete_*",
    "files_rag.move_*",
    "kde_wayland.input_*",
    "kde_wayland.window_*",
    "kde_wayland.type_*",
    "kde_wayland.key_*",
)

_TARGET_PRIORITY_KEYS: tuple[str, ...] = (
    "path",
    "rel_path",
    "file_path",
    "image_path",
    "repo_url",
    "url",
    "to",
    "recipient",
    "recipients",
    "slug",
    "query",
    "command",
    "unit",
    "service",
    "package",
    "selector",
    "target",
    "filename",
)

_TARGET_FALLBACK_KEYS: tuple[str, ...] = (
    "directory",
    "repo_path",
    "packages",
    "container",
    "backup_name",
    "repo_id",
    "attachment_id",
    "element",
    "ref",
    "key",
)


def _normalize_tier(tier: int | str | None) -> int | None:
    if tier is None or isinstance(tier, bool):
        return None
    if isinstance(tier, int):
        return tier
    cleaned = tier.strip().lower()
    if cleaned in {"0", "tier_0", "tier_0_read_only"}:
        return 0
    if cleaned in {"1", "tier_1", "tier_1_local_write"}:
        return 1
    if cleaned in {"2", "tier_2", "tier_2_privileged"}:
        return 2
    if cleaned in {"3", "tier_3", "tier_3_external_send"}:
        return 3
    return None


def classify_activity(
    event_type: str,
    tool_name: str | None,
    tier: int | str | None,
    *,
    session_id: str | None = None,
) -> tuple[EventScope, ActionType]:
    """Deterministically classify an audit entry into (event_scope, action_type)."""
    del session_id  # Scope depends on event_type & tool; deleted sessions null session_id.
    norm_event = (event_type or "").strip().lower()
    norm_tool = (tool_name or "").strip().lower()
    norm_tier = _normalize_tier(tier)

    if not norm_tool or norm_event in _SYSTEM_EVENT_TYPES:
        return ("system_ops", "system")

    if norm_tool in _SYSTEM_OPS_EXACT_TOOLS or norm_tool.startswith(_SYSTEM_OPS_PREFIXES):
        return ("system_ops", "system")

    if norm_tier == 3 or any(fnmatch.fnmatch(norm_tool, pat) for pat in _EXTERNAL_SEND_PATTERNS):
        return ("agent_chat", "external_send")

    if norm_tier == 2 or norm_tool in _PRIVILEGED_EXACT_TOOLS:
        return ("agent_chat", "privileged")

    if (
        norm_tier is None
        and norm_tool not in _NON_PRIVILEGED_FEDORA_TOOLS
        and (norm_tool.startswith("fedora_sys.dnf_") or norm_tool.startswith("fedora_sys.systemd_"))
    ):
        return ("agent_chat", "privileged")

    if (
        norm_tier == 1
        or norm_tool in _LOCAL_WRITE_EXACT_TOOLS
        or any(fnmatch.fnmatch(norm_tool, pat) for pat in _LOCAL_WRITE_PATTERNS)
    ):
        return ("agent_chat", "local_write")

    return ("agent_chat", "read")


def _coerce_mapping(raw: Mapping[str, Any] | str | None) -> Mapping[str, Any] | None:
    if raw is None:
        return None
    if isinstance(raw, Mapping):
        return raw
    if isinstance(raw, str):
        stripped = raw.strip()
        if not stripped:
            return None
        try:
            parsed = json.loads(stripped)
        except ValueError:
            return None
        return parsed if isinstance(parsed, Mapping) else None
    return None


def _format_target_value(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return " ".join(value.split())
    if isinstance(value, (list, tuple)):
        parts = [_format_target_value(item) for item in value]
        return ", ".join(p for p in parts if p)
    if isinstance(value, Mapping):
        return " ".join(json.dumps(dict(value), sort_keys=True, separators=(",", ":")).split())
    if isinstance(value, bool):
        return ""
    return str(value)


def sanitize_target_resource(
    raw_text: str | None,
    *,
    extra_secrets: Sequence[str] = (),
) -> str:
    """Scrub secrets via DLP and cap a target resource string at 240 chars."""
    if not raw_text:
        return ""
    collapsed = " ".join(raw_text.split())
    if not collapsed:
        return ""
    scrubbed = redact_secrets(collapsed, extra_secrets=extra_secrets)
    if len(scrubbed) <= MAX_TARGET_RESOURCE_CHARS:
        return scrubbed
    return scrubbed[: MAX_TARGET_RESOURCE_CHARS - 3] + "..."


def extract_target_resource(
    tool_name: str | None,
    arguments: Mapping[str, Any] | str | None,
    details: Mapping[str, Any] | str | None = None,
    *,
    extra_secrets: Sequence[str] = (),
) -> str:
    """Extract a concise, DLP-scrubbed human-readable target resource from tool arguments."""
    del tool_name  # Reserved for future tool-specific formatting.
    args_map = _coerce_mapping(arguments)
    details_map = _coerce_mapping(details)

    for source in (args_map, details_map):
        if source is None:
            continue
        for key in _TARGET_PRIORITY_KEYS:
            if key in source:
                formatted = _format_target_value(source.get(key))
                if formatted:
                    return sanitize_target_resource(formatted, extra_secrets=extra_secrets)

    for source in (args_map, details_map):
        if source is None:
            continue
        for key in _TARGET_FALLBACK_KEYS:
            if key in source:
                formatted = _format_target_value(source.get(key))
                if formatted:
                    return sanitize_target_resource(formatted, extra_secrets=extra_secrets)

    return ""
