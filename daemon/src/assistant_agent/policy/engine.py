"""Deterministic tiered policy gatekeeper for assistant-agent tool calls."""

from __future__ import annotations

import os
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any


class PolicyTier(StrEnum):
    """Deterministic risk tiers defined in AGENTS.md."""

    TIER_0_READ_ONLY = "tier_0_read_only"
    TIER_1_LOCAL_WRITE = "tier_1_local_write"
    TIER_2_PRIVILEGED = "tier_2_privileged"


class PolicyDecision(StrEnum):
    """Gatekeeper outcomes for a tool invocation."""

    AUTO_ALLOW = "auto_allow"
    REQUIRE_APPROVAL = "require_approval"
    REQUIRE_APPROVAL_AND_PKEXEC = "require_approval_and_pkexec"
    DENY = "deny"


@dataclass(frozen=True, slots=True)
class ToolPolicyRule:
    """Registered policy rule for a canonical MCP tool."""

    tool_name: str
    tier: PolicyTier
    description: str
    requires_dry_run: bool = False


@dataclass(frozen=True, slots=True)
class PolicyEvaluation:
    """Deterministic evaluation result for a tool invocation."""

    tool_name: str
    tier: PolicyTier | None
    decision: PolicyDecision
    reason: str
    requires_dry_run: bool
    requires_pkexec: bool


DEFAULT_TOOL_RULES: tuple[ToolPolicyRule, ...] = (
    # Phase 2: fedora_sys (Tier 0 — Read-Only)
    ToolPolicyRule(
        tool_name="fedora_sys.systemd_status",
        tier=PolicyTier.TIER_0_READ_ONLY,
        description="Inspect systemd unit status.",
        requires_dry_run=False,
    ),
    ToolPolicyRule(
        tool_name="fedora_sys.journalctl_query",
        tier=PolicyTier.TIER_0_READ_ONLY,
        description="Query bounded systemd journal logs.",
        requires_dry_run=False,
    ),
    ToolPolicyRule(
        tool_name="fedora_sys.dnf_check_update",
        tier=PolicyTier.TIER_0_READ_ONLY,
        description="Check available dnf5 package updates without modifying packages.",
        requires_dry_run=False,
    ),
    ToolPolicyRule(
        tool_name="fedora_sys.disk_usage",
        tier=PolicyTier.TIER_0_READ_ONLY,
        description="Inspect filesystem disk usage.",
        requires_dry_run=False,
    ),
    ToolPolicyRule(
        tool_name="fedora_sys.system_health",
        tier=PolicyTier.TIER_0_READ_ONLY,
        description="Inspect host RAM, load, power, and network health.",
        requires_dry_run=False,
    ),
    # Phase 2: dev_ops (Tier 0 — Read-Only)
    ToolPolicyRule(
        tool_name="dev_ops.git_status",
        tier=PolicyTier.TIER_0_READ_ONLY,
        description="Inspect git working tree status.",
        requires_dry_run=False,
    ),
    ToolPolicyRule(
        tool_name="dev_ops.git_diff",
        tier=PolicyTier.TIER_0_READ_ONLY,
        description="Inspect git diffs.",
        requires_dry_run=False,
    ),
    ToolPolicyRule(
        tool_name="dev_ops.git_log",
        tier=PolicyTier.TIER_0_READ_ONLY,
        description="Inspect git commit history.",
        requires_dry_run=False,
    ),
    ToolPolicyRule(
        tool_name="dev_ops.podman_ps",
        tier=PolicyTier.TIER_0_READ_ONLY,
        description="List rootless Podman containers.",
        requires_dry_run=False,
    ),
    ToolPolicyRule(
        tool_name="dev_ops.podman_logs",
        tier=PolicyTier.TIER_0_READ_ONLY,
        description="Read rootless Podman container logs.",
        requires_dry_run=False,
    ),
    # Phase 2: fedora_sys & dev_ops (Tier 1 — Local Write / State Change)
    ToolPolicyRule(
        tool_name="fedora_sys.systemd_user_action",
        tier=PolicyTier.TIER_1_LOCAL_WRITE,
        description="Start, stop, or restart a systemd --user service.",
        requires_dry_run=True,
    ),
    ToolPolicyRule(
        tool_name="dev_ops.git_commit",
        tier=PolicyTier.TIER_1_LOCAL_WRITE,
        description="Stage optional relative paths and create a local git commit.",
        requires_dry_run=True,
    ),
    ToolPolicyRule(
        tool_name="dev_ops.podman_container_action",
        tier=PolicyTier.TIER_1_LOCAL_WRITE,
        description="Start, stop, or restart a rootless Podman container.",
        requires_dry_run=True,
    ),
    ToolPolicyRule(
        tool_name="dev_ops.podman_sandbox_run",
        tier=PolicyTier.TIER_1_LOCAL_WRITE,
        description="Run a command inside a hardened, network-isolated rootless Podman container.",
        requires_dry_run=True,
    ),
    # Phase 2: fedora_sys (Tier 2 — Privileged / Destructive)
    ToolPolicyRule(
        tool_name="fedora_sys.systemd_system_action",
        tier=PolicyTier.TIER_2_PRIVILEGED,
        description="Start, stop, or restart a system-level systemd service via pkexec.",
        requires_dry_run=True,
    ),
    ToolPolicyRule(
        tool_name="fedora_sys.dnf_install_upgrade",
        tier=PolicyTier.TIER_2_PRIVILEGED,
        description="Install or upgrade system packages via dnf5 and pkexec.",
        requires_dry_run=True,
    ),
    # Phase 3: web_search (Tier 0 — Read-Only)
    ToolPolicyRule(
        tool_name="web_search.web_search",
        tier=PolicyTier.TIER_0_READ_ONLY,
        description="Search the web via local loopback SearXNG with DLP egress guard.",
        requires_dry_run=False,
    ),
    ToolPolicyRule(
        tool_name="web_search.fetch_page",
        tier=PolicyTier.TIER_0_READ_ONLY,
        description="Fetch a public web page with SSRF/DLP guards and extract readable text.",
        requires_dry_run=False,
    ),
)

_HARD_DENY_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(r"(?:^|[\s;|&`/])sudo(?:\s|$)", re.IGNORECASE),
        "Privilege escalation via sudo is forbidden; Tier 2 tools must use pkexec.",
    ),
    (
        re.compile(r"(?:^|[\s;|&`/])setenforce(?:\s|$)", re.IGNORECASE),
        "Disabling or modifying SELinux enforcement via setenforce is forbidden.",
    ),
    (
        re.compile(
            r"(?:^|[\s;|&`/])rm\s+(?:-[a-z]*r[a-z]*f|-[a-z]*f[a-z]*r|-r\s+-f|-f\s+-r)\s+/(?:\s|$|\*)"
            r"|(?:^|[\s;|&`/])rm\b[^\n]*--no-preserve-root",
            re.IGNORECASE,
        ),
        "Destructive root filesystem deletion (rm -rf /) is forbidden.",
    ),
    (
        re.compile(r"(?:^|[\s;|&`/])mkfs(?:\.[a-z0-9_+-]+)?(?:\s|$)", re.IGNORECASE),
        "Filesystem formatting via mkfs is forbidden.",
    ),
    (
        re.compile(r"(?:^|[\s;|&`/])dd\b[^\n]*\bof=/dev/", re.IGNORECASE),
        "Raw block device writes via dd of=/dev/... are forbidden.",
    ),
    (
        re.compile(r"(?:^|[\s;|&`/])(?:xdotool|xclip|xsel)(?:\s|$)", re.IGNORECASE),
        "X11-only tools (xdotool, xclip, xsel) are forbidden; use Wayland-native interfaces.",
    ),
    (
        re.compile(r"(?:^|[\s='\":/])0\.0\.0\.0(?::\d+)?(?:$|[\s'\",/])"),
        "Binding to 0.0.0.0 is forbidden; bind strictly to 127.0.0.1 or ::1.",
    ),
)

_PATH_EXACT_KEYS = frozenset(
    {
        "path",
        "paths",
        "file",
        "files",
        "file_path",
        "filepath",
        "dir",
        "directory",
        "root",
        "repo_path",
        "workdir",
        "cwd",
        "target",
        "source",
        "src",
        "dst",
        "dest",
        "destination",
    }
)
_PATH_SUFFIXES = ("_path", "_paths", "_dir", "_file", "_files")


def _is_path_key(key: str) -> bool:
    lowered = key.lower()
    return lowered in _PATH_EXACT_KEYS or lowered.endswith(_PATH_SUFFIXES)


def _iter_argument_strings(
    value: Any,
    *,
    parent_key: str | None = None,
) -> Iterable[tuple[str, bool]]:
    """Yield (text, is_path_candidate) pairs recursively from tool arguments."""
    if isinstance(value, Mapping):
        for key, item in value.items():
            key_str = str(key)
            yield (key_str, False)
            yield from _iter_argument_strings(item, parent_key=key_str)
    elif isinstance(value, (list, tuple, set, frozenset)):
        for item in value:
            yield from _iter_argument_strings(item, parent_key=parent_key)
    elif isinstance(value, os.PathLike):
        yield (os.fspath(value), True)
    elif isinstance(value, str):
        yield (value, bool(parent_key and _is_path_key(parent_key)))


def _check_hard_denies(arguments: Mapping[str, Any]) -> str | None:
    """Return a denial reason if any argument violates a hard invariant, else None."""
    for text, _ in _iter_argument_strings(arguments):
        if "\x00" in text:
            return "Null byte in tool arguments is forbidden."
        for pattern, reason in _HARD_DENY_PATTERNS:
            if pattern.search(text):
                return reason
    return None


def _check_allowlisted_paths(
    arguments: Mapping[str, Any],
    allowlisted_roots: Sequence[Path | str],
) -> str | None:
    """Validate all path-like arguments resolve inside at least one allowlisted root."""
    resolved_roots = [Path(root).expanduser().resolve() for root in allowlisted_roots]
    for text, is_path_candidate in _iter_argument_strings(arguments):
        if not is_path_candidate or not text.strip():
            continue
        if not resolved_roots:
            return f"Path {text!r} denied: allowlisted_roots is empty."
        candidate = Path(text).expanduser().resolve()
        if not any(candidate.is_relative_to(root) for root in resolved_roots):
            return (
                f"Path {text!r} (resolved to {str(candidate)!r}) escapes allowlisted directories."
            )
    return None


class PolicyEngine:
    """Pure, deterministic policy gatekeeper that evaluates tool calls before execution."""

    def __init__(self, rules: Iterable[ToolPolicyRule] = DEFAULT_TOOL_RULES) -> None:
        self._rules: dict[str, ToolPolicyRule] = {rule.tool_name: rule for rule in rules}

    def get_rule(self, tool_name: str) -> ToolPolicyRule | None:
        """Return the registered rule for tool_name, or None if unregistered."""
        return self._rules.get(tool_name)

    def list_rules(self) -> tuple[ToolPolicyRule, ...]:
        """Return all registered tool rules."""
        return tuple(self._rules.values())

    def evaluate(
        self,
        tool_name: str,
        arguments: Mapping[str, Any] | None = None,
        *,
        allowlisted_roots: Sequence[Path | str] | None = None,
    ) -> PolicyEvaluation:
        """Deterministically evaluate a tool call against the registry and hard guards."""
        rule = self._rules.get(tool_name)
        if rule is None:
            return PolicyEvaluation(
                tool_name=tool_name,
                tier=None,
                decision=PolicyDecision.DENY,
                reason=f"Tool {tool_name!r} is not registered in policy (fail-closed).",
                requires_dry_run=False,
                requires_pkexec=False,
            )

        args = arguments if arguments is not None else {}

        hard_deny_reason = _check_hard_denies(args)
        if hard_deny_reason is not None:
            return PolicyEvaluation(
                tool_name=tool_name,
                tier=rule.tier,
                decision=PolicyDecision.DENY,
                reason=hard_deny_reason,
                requires_dry_run=False,
                requires_pkexec=False,
            )

        if allowlisted_roots is not None:
            path_deny_reason = _check_allowlisted_paths(args, allowlisted_roots)
            if path_deny_reason is not None:
                return PolicyEvaluation(
                    tool_name=tool_name,
                    tier=rule.tier,
                    decision=PolicyDecision.DENY,
                    reason=path_deny_reason,
                    requires_dry_run=False,
                    requires_pkexec=False,
                )

        if rule.tier is PolicyTier.TIER_0_READ_ONLY:
            return PolicyEvaluation(
                tool_name=tool_name,
                tier=rule.tier,
                decision=PolicyDecision.AUTO_ALLOW,
                reason="Tier 0 read-only tool auto-allowed.",
                requires_dry_run=rule.requires_dry_run,
                requires_pkexec=False,
            )

        if rule.tier is PolicyTier.TIER_1_LOCAL_WRITE:
            return PolicyEvaluation(
                tool_name=tool_name,
                tier=rule.tier,
                decision=PolicyDecision.REQUIRE_APPROVAL,
                reason="Tier 1 local write requires dry-run preview and explicit user approval.",
                requires_dry_run=True,
                requires_pkexec=False,
            )

        return PolicyEvaluation(
            tool_name=tool_name,
            tier=rule.tier,
            decision=PolicyDecision.REQUIRE_APPROVAL_AND_PKEXEC,
            reason="Tier 2 privileged operation requires explicit user approval and pkexec.",
            requires_dry_run=rule.requires_dry_run,
            requires_pkexec=True,
        )
