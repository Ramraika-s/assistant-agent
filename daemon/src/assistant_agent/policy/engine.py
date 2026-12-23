"""Deterministic tiered policy gatekeeper for assistant-agent tool calls."""

from __future__ import annotations

import contextlib
import fnmatch
import getpass
import ipaddress
import os
import pwd
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from assistant_agent.cloud.privacy import REDACTED_USER_PLACEHOLDER
from assistant_agent.memory.dlp import contains_runtime_secret


class PolicyTier(StrEnum):
    """Deterministic risk tiers defined in AGENTS.md."""

    TIER_0_READ_ONLY = "tier_0_read_only"
    TIER_1_LOCAL_WRITE = "tier_1_local_write"
    TIER_1_NETWORK = "tier_1_network"
    TIER_2_PRIVILEGED = "tier_2_privileged"
    TIER_3_EXTERNAL_SEND_WRITE = "tier_3_external_send"
    TIER_4_FORBIDDEN = "tier_4_forbidden"


_INT_TO_POLICY_TIER: dict[int, PolicyTier] = {
    0: PolicyTier.TIER_0_READ_ONLY,
    1: PolicyTier.TIER_1_LOCAL_WRITE,
    2: PolicyTier.TIER_2_PRIVILEGED,
    3: PolicyTier.TIER_3_EXTERNAL_SEND_WRITE,
    4: PolicyTier.TIER_4_FORBIDDEN,
}


def _coerce_policy_tier(tier: PolicyTier | int | str) -> PolicyTier:
    if isinstance(tier, PolicyTier):
        return tier
    if isinstance(tier, int) and not isinstance(tier, bool):
        if tier in _INT_TO_POLICY_TIER:
            return _INT_TO_POLICY_TIER[tier]
        raise ValueError(f"Unsupported numeric policy tier: {tier!r}")
    return PolicyTier(tier)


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
    tool_supports_dry_run: bool = True

    def __post_init__(self) -> None:
        object.__setattr__(self, "tier", _coerce_policy_tier(self.tier))


@dataclass(frozen=True, slots=True)
class PolicyEvaluation:
    """Deterministic evaluation result for a tool invocation."""

    tool_name: str
    tier: PolicyTier | None
    decision: PolicyDecision
    reason: str
    requires_dry_run: bool
    requires_pkexec: bool
    tool_supports_dry_run: bool = True
    requires_send_pin: bool = False


DEFAULT_TOOL_RULES: tuple[ToolPolicyRule, ...] = (
    # Phase 2 / 6: fedora_sys (Tier 0 — Read-Only)
    ToolPolicyRule(
        tool_name="fedora_sys.get_current_time",
        tier=PolicyTier.TIER_0_READ_ONLY,
        description="Return the current local system date, time, weekday, and timezone.",
        requires_dry_run=False,
    ),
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
    # Phase 3: files_rag (Dynamic Tier 0/1 Read + Tier 0 RAG + Tier 1 CoW Write)
    ToolPolicyRule(
        tool_name="files_rag.list_directory",
        tier=PolicyTier.TIER_0_READ_ONLY,
        description="List directory entries (auto-allow common; Tier 1 approval elsewhere).",
        requires_dry_run=False,
    ),
    ToolPolicyRule(
        tool_name="files_rag.read_file",
        tier=PolicyTier.TIER_0_READ_ONLY,
        description="Read bounded file lines (auto-allow common; Tier 1 approval elsewhere).",
        requires_dry_run=False,
    ),
    ToolPolicyRule(
        tool_name="files_rag.search_files",
        tier=PolicyTier.TIER_0_READ_ONLY,
        description="Search files (auto-allow common folders; Tier 1 approval elsewhere).",
        requires_dry_run=False,
    ),
    ToolPolicyRule(
        tool_name="files_rag.rag_index_directory",
        tier=PolicyTier.TIER_0_READ_ONLY,
        description="Index non-sensitive Tier 0 common directory into local hybrid RAG.",
        requires_dry_run=False,
    ),
    ToolPolicyRule(
        tool_name="files_rag.rag_query",
        tier=PolicyTier.TIER_0_READ_ONLY,
        description="Query local hybrid FTS5 + vector RAG index.",
        requires_dry_run=False,
    ),
    ToolPolicyRule(
        tool_name="files_rag.write_or_edit_file",
        tier=PolicyTier.TIER_1_LOCAL_WRITE,
        description="Stage and apply a Tier 0 file edit via CoW workspace.",
        requires_dry_run=True,
    ),
    ToolPolicyRule(
        tool_name="files_rag.organize_directory",
        tier=PolicyTier.TIER_1_LOCAL_WRITE,
        description="Stage and apply relative moves inside a Tier 0 directory via CoW workspace.",
        requires_dry_run=True,
    ),
    ToolPolicyRule(
        tool_name="files_rag.workspace_discard_or_restore",
        tier=PolicyTier.TIER_1_LOCAL_WRITE,
        description="Discard an unapplied staged workspace job or restore original backup.",
        requires_dry_run=True,
    ),
    # Phase 14B: coding MCP server (assistant-code stdio server; gated by Plan/Ask/Code mode)
    ToolPolicyRule(
        tool_name="coding.code_read",
        tier=PolicyTier.TIER_0_READ_ONLY,
        description="Read a line-numbered slice of a text file in coding workspaces.",
        requires_dry_run=False,
        tool_supports_dry_run=False,
    ),
    ToolPolicyRule(
        tool_name="coding.code_glob",
        tier=PolicyTier.TIER_0_READ_ONLY,
        description="Discover project files via glob pattern skipping build/VCS caches.",
        requires_dry_run=False,
        tool_supports_dry_run=False,
    ),
    ToolPolicyRule(
        tool_name="coding.code_grep",
        tier=PolicyTier.TIER_0_READ_ONLY,
        description="Search project files by literal or regex pattern.",
        requires_dry_run=False,
        tool_supports_dry_run=False,
    ),
    ToolPolicyRule(
        tool_name="coding.code_bg_logs",
        tier=PolicyTier.TIER_0_READ_ONLY,
        description="Tail logs from a running background dev server process.",
        requires_dry_run=False,
        tool_supports_dry_run=False,
    ),
    ToolPolicyRule(
        tool_name="coding.code_bg_stop",
        tier=PolicyTier.TIER_0_READ_ONLY,
        description="Stop a managed background dev server process group cleanly.",
        requires_dry_run=False,
        tool_supports_dry_run=False,
    ),
    ToolPolicyRule(
        tool_name="coding.code_mkdir",
        tier=PolicyTier.TIER_1_LOCAL_WRITE,
        description="Create project directories (gated by Plan/Ask/Code + assistant-policy).",
        requires_dry_run=True,
        tool_supports_dry_run=False,
    ),
    ToolPolicyRule(
        tool_name="coding.code_edit",
        tier=PolicyTier.TIER_1_LOCAL_WRITE,
        description="Atomically patch a file (gated by Plan/Ask/Code + assistant-policy).",
        requires_dry_run=True,
        tool_supports_dry_run=False,
    ),
    ToolPolicyRule(
        tool_name="coding.code_write",
        tier=PolicyTier.TIER_1_LOCAL_WRITE,
        description="Atomically write a file (gated by Plan/Ask/Code + assistant-policy).",
        requires_dry_run=True,
        tool_supports_dry_run=False,
    ),
    ToolPolicyRule(
        tool_name="coding.code_run",
        tier=PolicyTier.TIER_1_LOCAL_WRITE,
        description="Run a build/test/shell command inside the bwrap sandbox.",
        requires_dry_run=True,
        tool_supports_dry_run=False,
    ),
    ToolPolicyRule(
        tool_name="coding.code_bg_start",
        tier=PolicyTier.TIER_1_LOCAL_WRITE,
        description="Start a background dev server in its own process group.",
        requires_dry_run=True,
        tool_supports_dry_run=False,
    ),
    # Phase 13B: Unified daemon-integrated agent-browser toolset
    ToolPolicyRule(
        tool_name="browser.run_task",
        tier=PolicyTier.TIER_0_READ_ONLY,
        description=(
            "Run an isolated BrowserSubagent mission with domain allowlist and action guardrails."
        ),
        requires_dry_run=False,
        tool_supports_dry_run=False,
    ),
    ToolPolicyRule(
        tool_name="browser.open",
        tier=PolicyTier.TIER_0_READ_ONLY,
        description="Navigate the isolated browser to a public http(s) URL.",
        requires_dry_run=False,
        tool_supports_dry_run=False,
    ),
    ToolPolicyRule(
        tool_name="browser.snapshot",
        tier=PolicyTier.TIER_0_READ_ONLY,
        description="Capture accessibility snapshot of the active browser page.",
        requires_dry_run=False,
        tool_supports_dry_run=False,
    ),
    ToolPolicyRule(
        tool_name="browser.read",
        tier=PolicyTier.TIER_0_READ_ONLY,
        description="Extract clean Markdown/text from the active tab or a public URL.",
        requires_dry_run=False,
        tool_supports_dry_run=False,
    ),
    ToolPolicyRule(
        tool_name="browser.inspect",
        tier=PolicyTier.TIER_0_READ_ONLY,
        description="Inspect browser console, errors, network requests, a11y, or vitals.",
        requires_dry_run=False,
        tool_supports_dry_run=False,
    ),
    ToolPolicyRule(
        tool_name="browser.screenshot",
        tier=PolicyTier.TIER_0_READ_ONLY,
        description="Capture a screenshot of the active browser page.",
        requires_dry_run=False,
        tool_supports_dry_run=False,
    ),
    ToolPolicyRule(
        tool_name="browser.close",
        tier=PolicyTier.TIER_0_READ_ONLY,
        description="Close the active isolated browser session.",
        requires_dry_run=False,
        tool_supports_dry_run=False,
    ),
    ToolPolicyRule(
        tool_name="browser.act",
        tier=PolicyTier.TIER_1_LOCAL_WRITE,
        description="Perform an interactive browser action (requires explicit user approval).",
        requires_dry_run=True,
        tool_supports_dry_run=False,
    ),
    # Phase 4: kde_wayland (Tier 0 — Read-Only / Local Display)
    ToolPolicyRule(
        tool_name="kde_wayland.audio_status",
        tier=PolicyTier.TIER_0_READ_ONLY,
        description="Inspect PipeWire default audio sink and source volume and mute state.",
        requires_dry_run=False,
    ),
    ToolPolicyRule(
        tool_name="kde_wayland.display_and_session_info",
        tier=PolicyTier.TIER_0_READ_ONLY,
        description="Inspect KDE Wayland session, power profile, battery, and display outputs.",
        requires_dry_run=False,
    ),
    ToolPolicyRule(
        tool_name="kde_wayland.desktop_notify",
        tier=PolicyTier.TIER_0_READ_ONLY,
        description="Send a local KDE desktop notification via notify-send.",
        requires_dry_run=False,
    ),
    # Phase 4: kde_wayland (Tier 1 — Local Write / State Change)
    ToolPolicyRule(
        tool_name="kde_wayland.clipboard_read",
        tier=PolicyTier.TIER_1_LOCAL_WRITE,
        description="Read the current Wayland clipboard via wl-paste (approval required).",
        requires_dry_run=True,
        tool_supports_dry_run=True,
    ),
    ToolPolicyRule(
        tool_name="kde_wayland.clipboard_write",
        tier=PolicyTier.TIER_1_LOCAL_WRITE,
        description="Write text to the Wayland clipboard via wl-copy (approval required).",
        requires_dry_run=True,
        tool_supports_dry_run=True,
    ),
    ToolPolicyRule(
        tool_name="kde_wayland.screenshot_capture",
        tier=PolicyTier.TIER_1_LOCAL_WRITE,
        description="Capture a Wayland screenshot via KDE Spectacle (approval required).",
        requires_dry_run=True,
        tool_supports_dry_run=True,
    ),
    ToolPolicyRule(
        tool_name="kde_wayland.audio_set_control",
        tier=PolicyTier.TIER_1_LOCAL_WRITE,
        description="Adjust PipeWire audio volume or mute state via wpctl (approval required).",
        requires_dry_run=True,
        tool_supports_dry_run=True,
    ),
    ToolPolicyRule(
        tool_name="kde_wayland.power_profile_set",
        tier=PolicyTier.TIER_1_LOCAL_WRITE,
        description="Set the active power profile via powerprofilesctl (approval required).",
        requires_dry_run=True,
        tool_supports_dry_run=True,
    ),
    # Phase 4: vision (Tier 0 for runtime/screenshots & common folders; Tier 1 elsewhere)
    ToolPolicyRule(
        tool_name="vision.inspect_image",
        tier=PolicyTier.TIER_0_READ_ONLY,
        description=(
            "Inspect a local image with the local vision model "
            "(auto-allow runtime/screenshots and common folders; Tier 1 approval elsewhere)."
        ),
        requires_dry_run=False,
        tool_supports_dry_run=True,
    ),
    # Phase 6: memory (Tier 0 — Read/Write/Forget with DLP guard & audit_log)
    ToolPolicyRule(
        tool_name="memory.search",
        tier=PolicyTier.TIER_0_READ_ONLY,
        description="Search persisted local AI memories using hybrid FTS5 and vector similarity.",
        requires_dry_run=False,
    ),
    ToolPolicyRule(
        tool_name="memory.save",
        tier=PolicyTier.TIER_0_READ_ONLY,
        description="Save a preference, fact, or workflow rule to local AI memory (DLP-checked).",
        requires_dry_run=False,
    ),
    ToolPolicyRule(
        tool_name="memory.forget",
        tier=PolicyTier.TIER_0_READ_ONLY,
        description="Forget matching local AI memories by query or ID.",
        requires_dry_run=False,
    ),
    # Phase 8: skills (Tier 0 — Read-Only Progressive Disclosure)
    ToolPolicyRule(
        tool_name="skills.load",
        tier=PolicyTier.TIER_0_READ_ONLY,
        description="Load full SKILL.md instructions for an enabled local skill by slug.",
        requires_dry_run=False,
    ),
    ToolPolicyRule(
        tool_name="skills.read_resource",
        tier=PolicyTier.TIER_0_READ_ONLY,
        description="Read a reference file inside an enabled skill's references/ directory.",
        requires_dry_run=False,
    ),
    # Phase 8: data (Tier 0 — Read-Only Personal Knowledge Vault)
    ToolPolicyRule(
        tool_name="data.list",
        tier=PolicyTier.TIER_0_READ_ONLY,
        description="List indexed files in the local data/ personal knowledge vault.",
        requires_dry_run=False,
    ),
    ToolPolicyRule(
        tool_name="data.search",
        tier=PolicyTier.TIER_0_READ_ONLY,
        description="Hybrid FTS5 and vector search across indexed files in the local data/ vault.",
        requires_dry_run=False,
    ),
    ToolPolicyRule(
        tool_name="data.read",
        tier=PolicyTier.TIER_0_READ_ONLY,
        description="Read extracted Markdown text or image metadata for a file in the data/ vault.",
        requires_dry_run=False,
    ),
    # Phase 10: Dynamic Tool Discovery (Tier 0 — Read-Only Meta-Tool)
    ToolPolicyRule(
        tool_name="tools.activate",
        tier=PolicyTier.TIER_0_READ_ONLY,
        description="Activate up to 3 toolsets for the current turn by server name or keyword.",
        requires_dry_run=False,
    ),
    # Phase 11.3: Parallel Subagent Delegation (Tier 0 — Read-Only Coordinator Gate)
    ToolPolicyRule(
        tool_name="subagent.delegate",
        tier=PolicyTier.TIER_0_READ_ONLY,
        description="Delegate 1 to 8 focused subtasks to bounded parallel subagents (max_depth=1).",
        requires_dry_run=False,
    ),
    # Phase 11: Cloud Gateway Consultation & Status (Tier 0 — Monitored & Budget-Gated)
    ToolPolicyRule(
        tool_name="cloud.consult",
        tier=PolicyTier.TIER_0_READ_ONLY,
        description="Consult a configured cloud LLM for hard reasoning (DLP + budget gated).",
        requires_dry_run=False,
    ),
    ToolPolicyRule(
        tool_name="cloud.status",
        tier=PolicyTier.TIER_0_READ_ONLY,
        description="Inspect live cloud provider health, rate limits, and Free/Paid budgets.",
        requires_dry_run=False,
    ),
    # Phase 9 / 10: Google Workspace (Opt-in — Tier 0 Read-Only, Tier 1 Draft, Tier 3 External)
    ToolPolicyRule(
        tool_name="google.list_accounts",
        tier=PolicyTier.TIER_0_READ_ONLY,
        description="List enabled Google Workspace accounts (metadata only, zero secrets).",
        requires_dry_run=False,
    ),
    ToolPolicyRule(
        tool_name="google.gmail_list",
        tier=PolicyTier.TIER_0_READ_ONLY,
        description="List Gmail messages with untrusted content wrapped.",
        requires_dry_run=False,
    ),
    ToolPolicyRule(
        tool_name="google.gmail_read",
        tier=PolicyTier.TIER_0_READ_ONLY,
        description="Read a Gmail message (untrusted content wrapped).",
        requires_dry_run=False,
    ),
    ToolPolicyRule(
        tool_name="google.calendar_list_events",
        tier=PolicyTier.TIER_0_READ_ONLY,
        description="List Google Calendar events (untrusted content wrapped).",
        requires_dry_run=False,
    ),
    ToolPolicyRule(
        tool_name="google.drive_list",
        tier=PolicyTier.TIER_0_READ_ONLY,
        description="List Google Drive files (untrusted content wrapped).",
        requires_dry_run=False,
    ),
    ToolPolicyRule(
        tool_name="google.drive_read",
        tier=PolicyTier.TIER_0_READ_ONLY,
        description="Read or export a Google Drive document/text file (untrusted content wrapped).",
        requires_dry_run=False,
    ),
    ToolPolicyRule(
        tool_name="google.gmail_create_draft",
        tier=PolicyTier.TIER_1_LOCAL_WRITE,
        description="Create a Gmail draft without sending (requires dry-run preview and approval).",
        requires_dry_run=True,
        tool_supports_dry_run=True,
    ),
    # Phase 9 / 10: GitHub (Opt-in — Tier 0 Read-Only; Tier 3 External Write defined below)
    ToolPolicyRule(
        tool_name="github.list_accounts",
        tier=PolicyTier.TIER_0_READ_ONLY,
        description="List enabled GitHub accounts (metadata only, zero secrets).",
        requires_dry_run=False,
    ),
    ToolPolicyRule(
        tool_name="github.list_repos",
        tier=PolicyTier.TIER_0_READ_ONLY,
        description="List GitHub repositories with untrusted content wrapped.",
        requires_dry_run=False,
    ),
    ToolPolicyRule(
        tool_name="github.list_issues",
        tier=PolicyTier.TIER_0_READ_ONLY,
        description="List GitHub repository issues (untrusted content wrapped).",
        requires_dry_run=False,
    ),
    ToolPolicyRule(
        tool_name="github.get_issue",
        tier=PolicyTier.TIER_0_READ_ONLY,
        description="Read a GitHub issue and comments (untrusted content wrapped).",
        requires_dry_run=False,
    ),
    ToolPolicyRule(
        tool_name="github.list_prs",
        tier=PolicyTier.TIER_0_READ_ONLY,
        description="List GitHub repository pull requests (untrusted content wrapped).",
        requires_dry_run=False,
    ),
    ToolPolicyRule(
        tool_name="github.get_pr_diff",
        tier=PolicyTier.TIER_0_READ_ONLY,
        description="Fetch GitHub PR metadata and unified diff (untrusted content wrapped).",
        requires_dry_run=False,
    ),
    ToolPolicyRule(
        tool_name="github.get_ci_runs",
        tier=PolicyTier.TIER_0_READ_ONLY,
        description="List GitHub Actions CI workflow runs (untrusted content wrapped).",
        requires_dry_run=False,
    ),
    ToolPolicyRule(
        tool_name="github.search_issues_and_prs",
        tier=PolicyTier.TIER_0_READ_ONLY,
        description="Search GitHub issues and pull requests (untrusted content wrapped).",
        requires_dry_run=False,
    ),
    # Phase 9: External Send / Write (Tier 3 — Kill-Switch + Approval + SHA-256 + Send PIN)
    ToolPolicyRule(
        tool_name="google.gmail_send",
        tier=PolicyTier.TIER_3_EXTERNAL_SEND_WRITE,
        description="Send an email via Gmail (Tier 3 kill-switch + Send PIN required).",
        requires_dry_run=True,
        tool_supports_dry_run=False,
    ),
    ToolPolicyRule(
        tool_name="google.gmail_send_draft",
        tier=PolicyTier.TIER_3_EXTERNAL_SEND_WRITE,
        description="Send an existing Gmail draft (Tier 3 kill-switch + Send PIN required).",
        requires_dry_run=True,
        tool_supports_dry_run=False,
    ),
    ToolPolicyRule(
        tool_name="google.calendar_create_event",
        tier=PolicyTier.TIER_3_EXTERNAL_SEND_WRITE,
        description="Create a Google Calendar event (Tier 3 kill-switch + Send PIN required).",
        requires_dry_run=True,
        tool_supports_dry_run=False,
    ),
    ToolPolicyRule(
        tool_name="google.calendar_update_event",
        tier=PolicyTier.TIER_3_EXTERNAL_SEND_WRITE,
        description="Update a Google Calendar event (Tier 3 kill-switch + Send PIN required).",
        requires_dry_run=True,
        tool_supports_dry_run=False,
    ),
    ToolPolicyRule(
        tool_name="google.calendar_delete_event",
        tier=PolicyTier.TIER_3_EXTERNAL_SEND_WRITE,
        description="Delete a Google Calendar event (Tier 3 kill-switch + Send PIN required).",
        requires_dry_run=True,
        tool_supports_dry_run=False,
    ),
    ToolPolicyRule(
        tool_name="google.drive_share",
        tier=PolicyTier.TIER_3_EXTERNAL_SEND_WRITE,
        description="Share a Google Drive file (Tier 3 kill-switch + Send PIN required).",
        requires_dry_run=True,
        tool_supports_dry_run=False,
    ),
    ToolPolicyRule(
        tool_name="google.drive_delete",
        tier=PolicyTier.TIER_3_EXTERNAL_SEND_WRITE,
        description="Delete a Google Drive file (Tier 3 kill-switch + Send PIN required).",
        requires_dry_run=True,
        tool_supports_dry_run=False,
    ),
    ToolPolicyRule(
        tool_name="github.create_issue",
        tier=PolicyTier.TIER_3_EXTERNAL_SEND_WRITE,
        description="Create a GitHub issue (Tier 3 kill-switch + Send PIN required).",
        requires_dry_run=True,
        tool_supports_dry_run=False,
    ),
    ToolPolicyRule(
        tool_name="github.create_comment",
        tier=PolicyTier.TIER_3_EXTERNAL_SEND_WRITE,
        description="Post a GitHub issue/PR comment (Tier 3 kill-switch + Send PIN required).",
        requires_dry_run=True,
        tool_supports_dry_run=False,
    ),
    ToolPolicyRule(
        tool_name="github.create_pr",
        tier=PolicyTier.TIER_3_EXTERNAL_SEND_WRITE,
        description="Create a GitHub pull request (Tier 3 kill-switch + Send PIN required).",
        requires_dry_run=True,
        tool_supports_dry_run=False,
    ),
    ToolPolicyRule(
        tool_name="github.merge_pr",
        tier=PolicyTier.TIER_3_EXTERNAL_SEND_WRITE,
        description="Merge a GitHub pull request (Tier 3 kill-switch + Send PIN required).",
        requires_dry_run=True,
        tool_supports_dry_run=False,
    ),
)

_TIER_3_WILDCARD_RE = re.compile(r"^[a-z0-9_-]+\.(?:send|publish)_[a-z0-9_]+$")


def _is_tier3_wildcard_tool(tool_name: str) -> bool:
    return bool(_TIER_3_WILDCARD_RE.fullmatch(tool_name.strip().lower()))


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


_CREDENTIAL_GUARD_PREFIXES: tuple[str, ...] = (
    "dev_ops.",
    "fedora_sys.",
    "files_rag.",
    "coding.",
    "web_search.",
    "browser.",
)
_CREDENTIAL_ARTIFACT_SUBSTRINGS: tuple[str, ...] = (
    "runtime/credentials",
    "google_token",
    "github_token",
    "google_client_secret",
    "google_accounts.json",
    "github_accounts.json",
    "cloud_providers.json",
    "custom_mcps.json",
    "daemon.token",
)


def _check_credential_exfiltration_guard(
    tool_name: str,
    arguments: Mapping[str, Any],
    *,
    home_dir: Path,
    repo_root: Path,
) -> str | None:
    """Return a Tier 4 denial reason if arguments reference credential files or runtime secrets."""
    if not tool_name.startswith(_CREDENTIAL_GUARD_PREFIXES):
        return None

    runtime_dir = (repo_root / "runtime").resolve(strict=False)
    credentials_dir = (runtime_dir / "credentials").resolve(strict=False)
    custom_mcps_file = (runtime_dir / "custom_mcps.json").resolve(strict=False)
    daemon_token_file = (runtime_dir / "daemon.token").resolve(strict=False)

    for text, is_path_candidate in _iter_argument_strings(arguments):
        if not text:
            continue
        variants = [text]
        if "%" in text:
            decoded = unquote(text)
            if decoded != text:
                variants.append(decoded)

        for candidate in variants:
            normalized = candidate.replace("\\", "/").lower()
            for marker in _CREDENTIAL_ARTIFACT_SUBSTRINGS:
                if marker in normalized:
                    return (
                        "Blocked by Tier 4 credential-exfiltration guard: access or "
                        f"reference to protected credentials artifact ({marker}) is forbidden."
                    )
            if contains_runtime_secret(candidate):
                return (
                    "Blocked by Tier 4 credential-exfiltration guard: "
                    "tool arguments contain a registered runtime secret or credential."
                )

        if is_path_candidate and text.strip():
            for base_candidate in (
                _resolve_for_policy(text, home_dir),
                (repo_root / text.strip()).resolve(strict=False)
                if not Path(text.strip()).expanduser().is_absolute()
                else None,
            ):
                if base_candidate is None:
                    continue
                if base_candidate in (
                    credentials_dir,
                    custom_mcps_file,
                    daemon_token_file,
                ) or base_candidate.is_relative_to(credentials_dir):
                    return (
                        "Blocked by Tier 4 credential-exfiltration guard: "
                        "resolved path targets protected runtime credentials."
                    )

    return None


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


class _PathSensitivity(StrEnum):
    TIER_0_COMMON = "tier_0_common"
    TIER_1_ELEVATED = "tier_1_elevated"
    HARD_DENY = "hard_deny"


_COMMON_DIR_NAMES: tuple[str, ...] = ("Documents", "Downloads", "Desktop")
_HARD_DENY_EXACT_PATHS: frozenset[Path] = frozenset(
    {
        Path("/etc/shadow"),
        Path("/etc/gshadow"),
        Path("/etc/sudoers"),
    }
)
_HARD_DENY_DIR_PREFIXES: tuple[Path, ...] = (Path("/etc/sudoers.d"), Path("/dev"))
_HARD_DENY_BROWSER_DB_NAMES: frozenset[str] = frozenset(
    {
        "login data",
        "cookies",
        "web data",
        "cookies.sqlite",
        "logins.json",
        "key4.db",
        "cert9.db",
    }
)
_SENSITIVE_HOME_REL_DIRS: tuple[tuple[str, ...], ...] = (
    (".ssh",),
    (".gnupg",),
    (".aws",),
    (".kube",),
    (".pki",),
    (".config",),
    (".local", "share", "keyrings"),
    (".password-store",),
)
_SENSITIVE_NAME_PATTERNS: tuple[str, ...] = (
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
    "*.p12",
    "*.pfx",
    "*.kdbx",
    ".netrc",
    ".git-credentials",
    "id_rsa*",
    "id_ed25519*",
    "*secret*",
    "*credential*",
    "*password*",
    "*token*",
)

_FILES_RAG_READ_TOOLS = frozenset(
    {
        "files_rag.list_directory",
        "files_rag.read_file",
        "files_rag.search_files",
    }
)
_FILES_RAG_PATH_KEYS = {
    "files_rag.list_directory": "path",
    "files_rag.read_file": "path",
    "files_rag.search_files": "directory",
    "files_rag.rag_index_directory": "directory",
    "files_rag.write_or_edit_file": "path",
    "files_rag.organize_directory": "directory",
}
_VISION_ALLOWED_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".webp"})


LOCAL_PATH_NORMALIZATION_NAMESPACES: frozenset[str] = frozenset(
    {"coding", "files_rag", "dev_ops", "fedora_sys", "vision"}
)
_LOCAL_NORMALIZE_PATH_KEYS: frozenset[str] = frozenset(
    {
        "path",
        "cwd",
        "repo_path",
        "directory",
        "dir",
        "file_path",
        "filepath",
        "workdir",
        "root",
    }
)
_DEFAULT_CWD_TOOLS: frozenset[str] = frozenset(
    {"coding.code_run", "coding.code_bg_start", "coding.code_glob", "coding.code_grep"}
)


def unredact_local_path(
    raw_path: str,
    *,
    home_dir: Path | None = None,
    workspace_path: Path | str | None = None,
) -> str:
    """Safely un-redact ``[REDACTED_USER]`` and expand ``~`` strictly for local checks.

    Returns a lexically normalized path string WITHOUT following symlinks so downstream
    Protected Blocklist checks can inspect both lexical and symlink-resolved targets.
    """
    cleaned = raw_path.strip()
    if not cleaned:
        return cleaned
    home = (home_dir if home_dir is not None else Path.home()).resolve(strict=False)
    username = home.name if home.parent == Path("/home") else (getpass.getuser() or home.name)
    home_redacted_prefix = f"/home/{REDACTED_USER_PLACEHOLDER}"
    if cleaned == home_redacted_prefix:
        cleaned = str(home)
    elif cleaned.startswith(f"{home_redacted_prefix}/"):
        cleaned = str(home / cleaned[len(home_redacted_prefix) + 1 :])
    if REDACTED_USER_PLACEHOLDER in cleaned:
        cleaned = cleaned.replace(REDACTED_USER_PLACEHOLDER, username)
    if cleaned == "~":
        cleaned = str(home)
    elif cleaned.startswith("~/"):
        cleaned = str(home / cleaned[2:])
    if (
        workspace_path is not None
        and str(workspace_path).strip()
        and not Path(cleaned).is_absolute()
    ):
        ws_unredacted = unredact_local_path(
            str(workspace_path),
            home_dir=home,
            workspace_path=None,
        )
        ws_base = Path(ws_unredacted).resolve(strict=False)
        return os.path.normpath(str(ws_base / cleaned))
    if Path(cleaned).is_absolute():
        return os.path.normpath(cleaned)
    return cleaned


def normalize_local_tool_path_args(
    canonical_name: str,
    arguments: Mapping[str, Any],
    *,
    home_dir: Path | None = None,
    workspace_path: Path | str | None = None,
) -> dict[str, Any]:
    """Normalize local path arguments before policy validation, blocklist checks, and dispatch."""
    normalized = dict(arguments)
    namespace = canonical_name.split(".", 1)[0] if "." in canonical_name else ""
    if namespace not in LOCAL_PATH_NORMALIZATION_NAMESPACES:
        return normalized
    for key in _LOCAL_NORMALIZE_PATH_KEYS:
        val = normalized.get(key)
        if isinstance(val, str) and val.strip():
            normalized[key] = unredact_local_path(
                val,
                home_dir=home_dir,
                workspace_path=workspace_path,
            )
    if (
        canonical_name in _DEFAULT_CWD_TOOLS
        and workspace_path is not None
        and str(workspace_path).strip()
    ):
        raw_cwd = normalized.get("cwd")
        if raw_cwd is None or (isinstance(raw_cwd, str) and raw_cwd.strip() in {"", "."}):
            normalized["cwd"] = unredact_local_path(
                ".",
                home_dir=home_dir,
                workspace_path=workspace_path,
            )
    return normalized


def _resolve_for_policy(raw_path: str, home_dir: Path) -> Path:
    unredacted = unredact_local_path(raw_path, home_dir=home_dir)
    if unredacted == "~" or unredacted.startswith("~/"):
        rel = unredacted[2:] if unredacted.startswith("~/") else ""
        candidate = home_dir / rel if rel else home_dir
    else:
        candidate = Path(unredacted).expanduser()
    return candidate.resolve(strict=False)


def _classify_files_rag_path(
    raw_path: str,
    *,
    home_dir: Path,
    repo_root: Path,
) -> tuple[_PathSensitivity, str, Path]:
    resolved = _resolve_for_policy(raw_path, home_dir)

    if resolved in _HARD_DENY_EXACT_PATHS:
        return (
            _PathSensitivity.HARD_DENY,
            f"Hard-denied system credential file: {resolved}",
            resolved,
        )
    for prefix in _HARD_DENY_DIR_PREFIXES:
        if resolved == prefix or resolved.is_relative_to(prefix):
            return _PathSensitivity.HARD_DENY, f"Hard-denied system path: {resolved}", resolved

    parts = resolved.parts
    if len(parts) >= 4 and parts[1] == "proc" and parts[3] == "mem":
        return (
            _PathSensitivity.HARD_DENY,
            f"Hard-denied process memory path: {resolved}",
            resolved,
        )

    if resolved.name.lower() in _HARD_DENY_BROWSER_DB_NAMES:
        return (
            _PathSensitivity.HARD_DENY,
            f"Hard-denied browser credential/cookie database: {resolved.name}",
            resolved,
        )

    runtime_dir = (repo_root / "runtime").resolve(strict=False)
    searxng_dir = runtime_dir / "searxng"
    if resolved == searxng_dir or resolved.is_relative_to(searxng_dir):
        return (
            _PathSensitivity.HARD_DENY,
            "Hard-denied project runtime SearXNG secrets directory.",
            resolved,
        )
    credentials_dir = runtime_dir / "credentials"
    if resolved == credentials_dir or resolved.is_relative_to(credentials_dir):
        return (
            _PathSensitivity.HARD_DENY,
            "Hard-denied project runtime credentials directory.",
            resolved,
        )
    if resolved.parent == runtime_dir and resolved.name.startswith("assistant_agent.db"):
        return (
            _PathSensitivity.HARD_DENY,
            f"Hard-denied project runtime database: {resolved.name}",
            resolved,
        )
    custom_mcps_file = runtime_dir / "custom_mcps.json"
    if resolved == custom_mcps_file or (
        resolved.parent == runtime_dir and resolved.name.startswith("custom_mcps.json")
    ):
        return (
            _PathSensitivity.HARD_DENY,
            "Hard-denied project runtime custom MCP config (may contain env credentials).",
            resolved,
        )
    daemon_token_file = runtime_dir / "daemon.token"
    if resolved == daemon_token_file or (
        resolved.parent == runtime_dir and resolved.name.startswith("daemon.token")
    ):
        return (
            _PathSensitivity.HARD_DENY,
            "Hard-denied project runtime daemon bearer token credentials file.",
            resolved,
        )

    for rel_parts in _SENSITIVE_HOME_REL_DIRS:
        sens_dir = home_dir.joinpath(*rel_parts)
        if resolved == sens_dir or resolved.is_relative_to(sens_dir):
            return (
                _PathSensitivity.TIER_1_ELEVATED,
                f"Sensitive directory matched ({'/'.join(rel_parts)}).",
                resolved,
            )

    lower_name = resolved.name.lower()
    for pattern in _SENSITIVE_NAME_PATTERNS:
        if fnmatch.fnmatch(lower_name, pattern):
            return (
                _PathSensitivity.TIER_1_ELEVATED,
                f"Sensitive file pattern matched ({pattern}).",
                resolved,
            )

    if resolved.is_relative_to(home_dir) and resolved != home_dir:
        rel_parts = resolved.relative_to(home_dir).parts
        if any(part.startswith(".") for part in rel_parts):
            return (
                _PathSensitivity.TIER_1_ELEVATED,
                "Hidden dotfile or dot-directory inside user home.",
                resolved,
            )

    common_roots = [home_dir / name for name in _COMMON_DIR_NAMES]
    if any(resolved == root or resolved.is_relative_to(root) for root in common_roots):
        return (
            _PathSensitivity.TIER_0_COMMON,
            "Non-sensitive path inside common folders (Documents/Downloads/Desktop).",
            resolved,
        )

    return (
        _PathSensitivity.TIER_1_ELEVATED,
        "Path outside common folders (Documents/Downloads/Desktop).",
        resolved,
    )


_BROWSER_LOCAL_PATH_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"file://", re.IGNORECASE), "file:// URI"),
    (re.compile(r"(?:^|[\s'\"(=:])/home/"), "/home/ local path"),
    (re.compile(r"(?:^|[\s'\"(=:])/root/"), "/root/ local path"),
    (re.compile(r"(?:^|[\s'\"(=:])/etc/"), "/etc/ local path"),
    (re.compile(r"(?:^|[\s'\"(=:])/var/"), "/var/ local path"),
    (re.compile(r"(?:^|[\s'\"(=:])~/"), "~/ home path"),
    (re.compile(r"(?:^|[\s'\"(=:])[A-Za-z]:\\"), "Windows drive path"),
)

_BROWSER_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"), "private key header"),
    (
        re.compile(r"\b(?:sk-[A-Za-z0-9_-]{8,}|ghp_[A-Za-z0-9]{10,}|gho_[A-Za-z0-9]{10,})"),
        "API key or GitHub token",
    ),
    (
        re.compile(r"\b(?:github_pat_[A-Za-z0-9_]{10,}|glpat-[A-Za-z0-9_-]{10,})"),
        "GitHub/GitLab personal access token",
    ),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "AWS access key ID"),
    (re.compile(r"\bBearer\s+\S+"), "Bearer authorization token"),
    (
        re.compile(r"authorization\s*:\s*bearer\s+\S+", re.IGNORECASE),
        "Authorization Bearer header",
    ),
    (
        re.compile(
            r"\b(?:password|passwd|pwd|token|secret|api[_-]?key|access[_-]?key|private[_-]?key)"
            r"\s*[:=]\s*\S+",
            re.IGNORECASE,
        ),
        "credential assignment",
    ),
)

_BROWSER_LOCAL_HOSTNAMES = frozenset({"localhost", "ip6-localhost", "ip6-loopback"})
_BROWSER_LOCAL_SUFFIXES = (".localhost", ".local", ".internal", ".home.arpa")
_GENERIC_USERNAMES = frozenset({"home", "root", "user", "nobody"})
_OUTBOUND_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_OUTBOUND_CC_RE = re.compile(r"(?<!\d)\d(?:[ -]?\d){12,18}(?!\d)")


def _browser_usernames(home_dir: Path) -> set[str]:
    candidates: list[str] = [home_dir.name]
    with contextlib.suppress(OSError):
        candidates.append(os.getlogin())
    with contextlib.suppress(KeyError):
        candidates.append(pwd.getpwuid(os.getuid()).pw_name)
    env_user = os.environ.get("USER")
    if env_user:
        candidates.append(env_user)
    return {
        c.strip()
        for c in candidates
        if len(c.strip()) >= 3 and c.strip().lower() not in _GENERIC_USERNAMES
    }


def _check_browser_dlp_text(text: str, *, usernames: set[str]) -> str | None:
    variants = [text]
    if "%" in text:
        decoded = unquote(text)
        if decoded != text:
            variants.append(decoded)

    for candidate in variants:
        for pattern, label in _BROWSER_LOCAL_PATH_PATTERNS:
            if pattern.search(candidate):
                return f"Browser input blocked by DLP guard: {label}."
        for username in usernames:
            escaped = re.escape(username)
            user_ctx_re = re.compile(
                rf"(?:/{escaped}/|\\{escaped}\\|\b~{escaped}\b|\b{escaped}@"
                rf"|\b(?:user|username|login)\s*[:=]\s*{escaped}\b)",
                re.IGNORECASE,
            )
            if user_ctx_re.search(candidate):
                return (
                    "Browser input blocked by DLP guard: "
                    "local username in path or credential context."
                )
        for pattern, label in _BROWSER_SECRET_PATTERNS:
            if pattern.search(candidate):
                return f"Browser input blocked by DLP guard: {label}."
    return None


def _check_browser_url_ssrf(url: str) -> str | None:
    cleaned = url.strip()
    if not cleaned:
        return "Browser URL cannot be empty."
    if any(ch.isspace() or ord(ch) < 32 for ch in cleaned):
        return "Browser URL contains invalid whitespace or control characters."

    parsed = urlsplit(cleaned)
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"}:
        return f"Browser URL blocked by SSRF guard: scheme {parsed.scheme!r} is not http/https."
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        return "Browser URL blocked by SSRF guard: embedded credentials are forbidden."

    hostname = parsed.hostname
    if not hostname:
        return "Browser URL blocked by SSRF guard: missing hostname."

    lower_host = hostname.lower().rstrip(".")
    if lower_host in _BROWSER_LOCAL_HOSTNAMES or lower_host.endswith(_BROWSER_LOCAL_SUFFIXES):
        return f"Browser URL blocked by SSRF guard: local hostname {hostname!r} is forbidden."

    try:
        ip = ipaddress.ip_address(lower_host)
    except ValueError:
        return None

    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped

    if (
        ip.is_loopback
        or ip.is_private
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
        or not ip.is_global
    ):
        return f"Browser URL blocked by SSRF guard: non-public IP {hostname!r} is forbidden."

    return None


_RESERVED_BUILTIN_SERVERS = frozenset(
    {
        "fedora_sys",
        "dev_ops",
        "web_search",
        "files_rag",
        "browser",
        "kde_wayland",
        "google",
        "github",
        "data",
        "memory",
        "web",
        "file",
        "git",
        "screen",
        "vision",
        "skills",
        "tools",
        "cloud",
        "subagent",
    }
)

_ALLOWED_CUSTOM_POLICY_TIERS = frozenset(
    {
        PolicyTier.TIER_0_READ_ONLY,
        PolicyTier.TIER_1_LOCAL_WRITE,
        PolicyTier.TIER_3_EXTERNAL_SEND_WRITE,
    }
)


def _coerce_custom_policy_tier(default_tier: PolicyTier | str) -> PolicyTier:
    if isinstance(default_tier, str) and default_tier == "tier_1_workspace_write":
        return PolicyTier.TIER_1_LOCAL_WRITE
    tier = _coerce_policy_tier(default_tier)
    if tier not in _ALLOWED_CUSTOM_POLICY_TIERS:
        raise ValueError(
            f"Custom MCP default_tier {default_tier!r} is not permitted; "
            "allowed: tier_0_read_only, tier_1_workspace_write, tier_3_external_send."
        )
    return tier


class PolicyEngine:
    """Pure, deterministic policy gatekeeper that evaluates tool calls before execution."""

    def __init__(
        self,
        rules: Iterable[ToolPolicyRule] = DEFAULT_TOOL_RULES,
        *,
        home_dir: Path | None = None,
        repo_root: Path | None = None,
        external_send_state_provider: Callable[[], tuple[bool, bool]] | None = None,
    ) -> None:
        self._rules: dict[str, ToolPolicyRule] = {rule.tool_name: rule for rule in rules}
        self._custom_server_tools: dict[str, set[str]] = {}
        self._home_dir = (home_dir or Path.home()).resolve(strict=False)
        self._repo_root = (repo_root or Path(__file__).resolve().parents[4]).resolve(strict=False)
        self._external_send_state_provider = external_send_state_provider
        self._has_custom_external_send_provider = external_send_state_provider is not None

    def register_custom_server_tools(
        self,
        server_id: str,
        tool_names: Sequence[str],
        default_tier: PolicyTier | str = PolicyTier.TIER_1_LOCAL_WRITE,
    ) -> list[ToolPolicyRule]:
        """Register or replace dynamic policy rules for a connected custom MCP server."""
        clean_id = server_id.strip()
        if not clean_id or "." in clean_id or "__" in clean_id:
            raise ValueError(f"Invalid custom MCP server_id: {server_id!r}")
        if clean_id in _RESERVED_BUILTIN_SERVERS:
            raise ValueError(f"Cannot register custom tools under reserved server_id {clean_id!r}.")
        tier = _coerce_custom_policy_tier(default_tier)
        self.unregister_custom_server_tools(clean_id)

        registered: list[ToolPolicyRule] = []
        canonical_set: set[str] = set()
        for raw_tool in tool_names:
            tool = raw_tool.strip()
            if not tool or "." in tool:
                raise ValueError(f"Invalid custom MCP tool name {raw_tool!r} for {clean_id!r}")
            canonical = f"{clean_id}.{tool}"
            if canonical in self._rules:
                raise ValueError(f"Cannot overwrite existing policy rule {canonical!r}")
            if tier is PolicyTier.TIER_0_READ_ONLY:
                rule = ToolPolicyRule(
                    tool_name=canonical,
                    tier=PolicyTier.TIER_0_READ_ONLY,
                    description=f"Custom MCP ({clean_id}) tool {tool} (Tier 0 read-only).",
                    requires_dry_run=False,
                    tool_supports_dry_run=False,
                )
            elif tier is PolicyTier.TIER_3_EXTERNAL_SEND_WRITE:
                rule = ToolPolicyRule(
                    tool_name=canonical,
                    tier=PolicyTier.TIER_3_EXTERNAL_SEND_WRITE,
                    description=(
                        f"Custom MCP ({clean_id}) tool {tool} (Tier 3 external send/write)."
                    ),
                    requires_dry_run=True,
                    tool_supports_dry_run=False,
                )
            else:
                rule = ToolPolicyRule(
                    tool_name=canonical,
                    tier=PolicyTier.TIER_1_LOCAL_WRITE,
                    description=f"Custom MCP ({clean_id}) tool {tool} (Tier 1 approval required).",
                    requires_dry_run=True,
                    tool_supports_dry_run=False,
                )
            self._rules[canonical] = rule
            canonical_set.add(canonical)
            registered.append(rule)

        self._custom_server_tools[clean_id] = canonical_set
        return registered

    def unregister_custom_server_tools(self, server_id: str) -> int:
        """Remove all dynamic policy rules belonging to a custom MCP server."""
        clean_id = server_id.strip()
        tracked = self._custom_server_tools.pop(clean_id, None)
        if not tracked:
            return 0
        removed = 0
        for canonical in tracked:
            if self._rules.pop(canonical, None) is not None:
                removed += 1
        return removed

    def set_external_send_state_provider(self, provider: Callable[[], tuple[bool, bool]]) -> None:
        """Attach a live (external_send_enabled, pin_configured) state provider."""
        self._external_send_state_provider = provider
        self._has_custom_external_send_provider = True

    def get_rule(self, tool_name: str) -> ToolPolicyRule | None:
        """Return the registered rule for tool_name (or Tier 3 wildcard), or None."""
        rule = self._rules.get(tool_name)
        if rule is not None:
            return rule
        if _is_tier3_wildcard_tool(tool_name):
            return ToolPolicyRule(
                tool_name=tool_name,
                tier=PolicyTier.TIER_3_EXTERNAL_SEND_WRITE,
                description="External send/publish action gated by Tier 3 policy.",
                requires_dry_run=True,
                tool_supports_dry_run=False,
            )
        return None

    def list_rules(self) -> tuple[ToolPolicyRule, ...]:
        """Return all registered tool rules."""
        return tuple(self._rules.values())

    def registered_tool_names(self) -> set[str]:
        """Return the set of canonical tool names registered in this policy engine."""
        return set(self._rules.keys())

    def _resolve_external_send_flags(
        self,
        external_send_enabled: bool | None,
        send_pin_configured: bool | None,
    ) -> tuple[bool, bool]:
        if external_send_enabled is not None and send_pin_configured is not None:
            return bool(external_send_enabled), bool(send_pin_configured)
        if self._external_send_state_provider is not None:
            prov_enabled, prov_pin = self._external_send_state_provider()
            return (
                bool(external_send_enabled)
                if external_send_enabled is not None
                else bool(prov_enabled),
                bool(send_pin_configured) if send_pin_configured is not None else bool(prov_pin),
            )
        return bool(external_send_enabled), bool(send_pin_configured)

    def evaluate(
        self,
        tool_name: str,
        arguments: Mapping[str, Any] | None = None,
        *,
        allowlisted_roots: Sequence[Path | str] | None = None,
        external_send_enabled: bool | None = None,
        send_pin_configured: bool | None = None,
        permission_mode: str = "request_review",
    ) -> PolicyEvaluation:
        """Deterministically evaluate a tool call against the registry and hard guards.

        Hard ceiling invariant: ``permission_mode`` (including ``'turbo'``) can NEVER bypass
        hard denies, the immutable Protected Blocklist / credential-exfiltration guard,
        Tier 2 (``pkexec``), Tier 3 (Send PIN), or Tier 4 (forbidden).
        """
        _ = permission_mode  # Explicitly accepted for caller symmetry; never weakens tiers.
        rule = self.get_rule(tool_name)
        if rule is None:
            return PolicyEvaluation(
                tool_name=tool_name,
                tier=None,
                decision=PolicyDecision.DENY,
                reason=f"Tool {tool_name!r} is not registered in policy (fail-closed).",
                requires_dry_run=False,
                requires_pkexec=False,
                requires_send_pin=False,
            )

        is_tier3 = rule.tier is PolicyTier.TIER_3_EXTERNAL_SEND_WRITE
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
                requires_send_pin=is_tier3,
            )

        exfil_deny_reason = _check_credential_exfiltration_guard(
            tool_name,
            args,
            home_dir=self._home_dir,
            repo_root=self._repo_root,
        )
        if exfil_deny_reason is not None:
            return PolicyEvaluation(
                tool_name=tool_name,
                tier=PolicyTier.TIER_4_FORBIDDEN,
                decision=PolicyDecision.DENY,
                reason=exfil_deny_reason,
                requires_dry_run=False,
                requires_pkexec=False,
                tool_supports_dry_run=rule.tool_supports_dry_run,
                requires_send_pin=False,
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
                    requires_send_pin=is_tier3,
                )

        if tool_name == "vision.inspect_image":
            vision_eval = self._evaluate_vision_policy(tool_name, rule, args)
            if vision_eval is not None:
                return vision_eval

        if tool_name in _FILES_RAG_PATH_KEYS:
            path_eval = self._evaluate_files_rag_path(tool_name, rule, args)
            if path_eval is not None:
                return path_eval

        if tool_name.startswith("browser."):
            browser_eval = self._evaluate_browser_policy(tool_name, rule, args)
            if browser_eval is not None:
                return browser_eval

        if tool_name.startswith("web_search."):
            web_eval = self._evaluate_web_search_policy(tool_name, rule, args)
            if web_eval is not None:
                return web_eval

        if rule.tier is PolicyTier.TIER_4_FORBIDDEN:
            return PolicyEvaluation(
                tool_name=tool_name,
                tier=rule.tier,
                decision=PolicyDecision.DENY,
                reason="Tool is classified as Tier 4 forbidden.",
                requires_dry_run=False,
                requires_pkexec=False,
                tool_supports_dry_run=rule.tool_supports_dry_run,
                requires_send_pin=False,
            )

        if is_tier3:
            ext_enabled, pin_configured = self._resolve_external_send_flags(
                external_send_enabled, send_pin_configured
            )
            if not ext_enabled:
                return PolicyEvaluation(
                    tool_name=tool_name,
                    tier=rule.tier,
                    decision=PolicyDecision.DENY,
                    reason=(
                        "External send/write actions are disabled in Settings "
                        "(External Send kill-switch is OFF)."
                    ),
                    requires_dry_run=False,
                    requires_pkexec=False,
                    tool_supports_dry_run=rule.tool_supports_dry_run,
                    requires_send_pin=True,
                )
            if not pin_configured:
                return PolicyEvaluation(
                    tool_name=tool_name,
                    tier=rule.tier,
                    decision=PolicyDecision.DENY,
                    reason=(
                        "A 6+ character Send PIN must be configured in Settings before "
                        "external send/write actions can be requested."
                    ),
                    requires_dry_run=False,
                    requires_pkexec=False,
                    tool_supports_dry_run=rule.tool_supports_dry_run,
                    requires_send_pin=True,
                )
            return PolicyEvaluation(
                tool_name=tool_name,
                tier=rule.tier,
                decision=PolicyDecision.REQUIRE_APPROVAL,
                reason=(
                    "Tier 3 external send/write requires dry-run preview, explicit user "
                    "approval, and Send PIN verification."
                ),
                requires_dry_run=True,
                requires_pkexec=False,
                tool_supports_dry_run=rule.tool_supports_dry_run,
                requires_send_pin=True,
            )

        if rule.tier is PolicyTier.TIER_0_READ_ONLY:
            return PolicyEvaluation(
                tool_name=tool_name,
                tier=rule.tier,
                decision=PolicyDecision.AUTO_ALLOW,
                reason="Tier 0 read-only tool auto-allowed.",
                requires_dry_run=rule.requires_dry_run,
                requires_pkexec=False,
                tool_supports_dry_run=rule.tool_supports_dry_run,
            )

        if rule.tier is PolicyTier.TIER_1_LOCAL_WRITE:
            return PolicyEvaluation(
                tool_name=tool_name,
                tier=rule.tier,
                decision=PolicyDecision.REQUIRE_APPROVAL,
                reason="Tier 1 local write requires dry-run preview and explicit user approval.",
                requires_dry_run=True,
                requires_pkexec=False,
                tool_supports_dry_run=rule.tool_supports_dry_run,
            )

        return PolicyEvaluation(
            tool_name=tool_name,
            tier=rule.tier,
            decision=PolicyDecision.REQUIRE_APPROVAL_AND_PKEXEC,
            reason="Tier 2 privileged operation requires explicit user approval and pkexec.",
            requires_dry_run=rule.requires_dry_run,
            requires_pkexec=True,
            tool_supports_dry_run=rule.tool_supports_dry_run,
        )

    def _evaluate_files_rag_path(
        self,
        tool_name: str,
        rule: ToolPolicyRule,
        args: Mapping[str, Any],
    ) -> PolicyEvaluation | None:
        arg_key = _FILES_RAG_PATH_KEYS[tool_name]
        raw_path = args.get(arg_key)
        if not isinstance(raw_path, str) or not raw_path.strip():
            return PolicyEvaluation(
                tool_name=tool_name,
                tier=rule.tier,
                decision=PolicyDecision.DENY,
                reason=f"Missing or invalid {arg_key!r} argument for {tool_name}.",
                requires_dry_run=False,
                requires_pkexec=False,
            )

        level, reason, resolved = _classify_files_rag_path(
            raw_path,
            home_dir=self._home_dir,
            repo_root=self._repo_root,
        )
        if level is _PathSensitivity.HARD_DENY:
            return PolicyEvaluation(
                tool_name=tool_name,
                tier=rule.tier,
                decision=PolicyDecision.DENY,
                reason=reason,
                requires_dry_run=False,
                requires_pkexec=False,
            )

        if tool_name in _FILES_RAG_READ_TOOLS:
            if level is _PathSensitivity.TIER_1_ELEVATED:
                return PolicyEvaluation(
                    tool_name=tool_name,
                    tier=PolicyTier.TIER_1_LOCAL_WRITE,
                    decision=PolicyDecision.REQUIRE_APPROVAL,
                    reason=f"Elevated path requires explicit approval: {reason}",
                    requires_dry_run=True,
                    requires_pkexec=False,
                )
            return None

        # rag_index_directory, write_or_edit_file, organize_directory require TIER_0_COMMON.
        if level is not _PathSensitivity.TIER_0_COMMON:
            return PolicyEvaluation(
                tool_name=tool_name,
                tier=rule.tier,
                decision=PolicyDecision.DENY,
                reason=f"{tool_name} is restricted to non-sensitive Tier 0 folders: {reason}",
                requires_dry_run=False,
                requires_pkexec=False,
            )

        if tool_name == "files_rag.organize_directory":
            moves = args.get("moves")
            if isinstance(moves, Sequence) and not isinstance(moves, (str, bytes)):
                for move in moves:
                    if not isinstance(move, Mapping):
                        continue
                    for move_key in ("src", "dst"):
                        rel = move.get(move_key)
                        if isinstance(rel, str) and rel.strip():
                            move_target = str(resolved / rel.strip())
                            m_level, m_reason, _ = _classify_files_rag_path(
                                move_target,
                                home_dir=self._home_dir,
                                repo_root=self._repo_root,
                            )
                            if m_level is not _PathSensitivity.TIER_0_COMMON:
                                return PolicyEvaluation(
                                    tool_name=tool_name,
                                    tier=rule.tier,
                                    decision=PolicyDecision.DENY,
                                    reason=(
                                        f"Move {move_key}={rel!r} violates Tier 0 policy: "
                                        f"{m_reason}"
                                    ),
                                    requires_dry_run=False,
                                    requires_pkexec=False,
                                )

        return None

    def _evaluate_browser_policy(
        self,
        tool_name: str,
        rule: ToolPolicyRule,
        args: Mapping[str, Any],
    ) -> PolicyEvaluation | None:
        usernames = _browser_usernames(self._home_dir)
        for text, _ in _iter_argument_strings(args):
            dlp_reason = _check_browser_dlp_text(text, usernames=usernames)
            if dlp_reason is not None:
                return PolicyEvaluation(
                    tool_name=tool_name,
                    tier=rule.tier,
                    decision=PolicyDecision.DENY,
                    reason=dlp_reason,
                    requires_dry_run=False,
                    requires_pkexec=False,
                    tool_supports_dry_run=rule.tool_supports_dry_run,
                )

        if tool_name == "browser.open":
            url_val = args.get("url")
            if not isinstance(url_val, str) or not url_val.strip():
                return PolicyEvaluation(
                    tool_name=tool_name,
                    tier=rule.tier,
                    decision=PolicyDecision.DENY,
                    reason="browser.open requires a non-empty 'url' argument.",
                    requires_dry_run=False,
                    requires_pkexec=False,
                    tool_supports_dry_run=rule.tool_supports_dry_run,
                )
            ssrf_reason = _check_browser_url_ssrf(url_val)
            if ssrf_reason is not None:
                return PolicyEvaluation(
                    tool_name=tool_name,
                    tier=rule.tier,
                    decision=PolicyDecision.DENY,
                    reason=ssrf_reason,
                    requires_dry_run=False,
                    requires_pkexec=False,
                    tool_supports_dry_run=rule.tool_supports_dry_run,
                )
        elif "url" in args and isinstance(args["url"], str) and args["url"].strip():
            ssrf_reason = _check_browser_url_ssrf(args["url"])
            if ssrf_reason is not None:
                return PolicyEvaluation(
                    tool_name=tool_name,
                    tier=rule.tier,
                    decision=PolicyDecision.DENY,
                    reason=ssrf_reason,
                    requires_dry_run=False,
                    requires_pkexec=False,
                    tool_supports_dry_run=rule.tool_supports_dry_run,
                )

        if (
            tool_name == "browser.act"
            and args.get("action") == "tabs"
            and args.get("tab_action") == "list"
        ):
            return PolicyEvaluation(
                tool_name=tool_name,
                tier=PolicyTier.TIER_0_READ_ONLY,
                decision=PolicyDecision.AUTO_ALLOW,
                reason="Listing browser tabs is read-only.",
                requires_dry_run=False,
                requires_pkexec=False,
                tool_supports_dry_run=False,
            )

        return None

    def _evaluate_web_search_policy(
        self,
        tool_name: str,
        rule: ToolPolicyRule,
        args: Mapping[str, Any],
    ) -> PolicyEvaluation | None:
        usernames = _browser_usernames(self._home_dir)

        def _deny(reason: str) -> PolicyEvaluation:
            return PolicyEvaluation(
                tool_name=tool_name,
                tier=rule.tier,
                decision=PolicyDecision.DENY,
                reason=reason,
                requires_dry_run=False,
                requires_pkexec=False,
                tool_supports_dry_run=rule.tool_supports_dry_run,
            )

        for text, _ in _iter_argument_strings(args):
            dlp_reason = _check_browser_dlp_text(text, usernames=usernames)
            if dlp_reason is not None:
                return _deny(dlp_reason.replace("Browser input", "Outbound web_search"))
            if _OUTBOUND_EMAIL_RE.search(text):
                return _deny("Outbound web_search blocked by DLP guard: email address.")
            for match in _OUTBOUND_CC_RE.finditer(text):
                digits = re.sub(r"\D", "", match.group(0))
                if 13 <= len(digits) <= 19:
                    return _deny(
                        "Outbound web_search blocked by DLP guard: credit-card-like digit sequence."
                    )

        if tool_name == "web_search.web_search" and "query" in args:
            query_val = args.get("query")
            if not isinstance(query_val, str) or not query_val.strip():
                return _deny("web_search.web_search requires a non-empty 'query' string.")
            if len(query_val.strip()) > 300:
                return _deny(
                    "web_search.web_search blocked by DLP guard: "
                    f"query exceeds max length ({len(query_val.strip())} > 300)."
                )

        if tool_name == "web_search.fetch_page" and "url" in args:
            url_val = args.get("url")
            if not isinstance(url_val, str) or not url_val.strip():
                return _deny("web_search.fetch_page requires a non-empty 'url' string.")
            ssrf_reason = _check_browser_url_ssrf(url_val)
            if ssrf_reason is not None:
                return _deny(ssrf_reason.replace("Browser URL", "web_search URL"))

        return None

    def _evaluate_vision_policy(
        self,
        tool_name: str,
        rule: ToolPolicyRule,
        args: Mapping[str, Any],
    ) -> PolicyEvaluation | None:
        raw_path = args.get("path")
        if not isinstance(raw_path, str) or not raw_path.strip():
            return PolicyEvaluation(
                tool_name=tool_name,
                tier=rule.tier,
                decision=PolicyDecision.DENY,
                reason="Missing or invalid 'path' argument for vision.inspect_image.",
                requires_dry_run=False,
                requires_pkexec=False,
                tool_supports_dry_run=rule.tool_supports_dry_run,
            )

        cleaned = raw_path.strip()
        if cleaned == "~" or cleaned.startswith("~/"):
            rel = cleaned[2:] if cleaned.startswith("~/") else ""
            candidate = self._home_dir / rel if rel else self._home_dir
        else:
            p = Path(cleaned).expanduser()
            candidate = p if p.is_absolute() else (self._repo_root / p)
        resolved = candidate.resolve(strict=False)

        level, reason, _ = _classify_files_rag_path(
            str(resolved),
            home_dir=self._home_dir,
            repo_root=self._repo_root,
        )
        if level is _PathSensitivity.HARD_DENY:
            return PolicyEvaluation(
                tool_name=tool_name,
                tier=rule.tier,
                decision=PolicyDecision.DENY,
                reason=reason,
                requires_dry_run=False,
                requires_pkexec=False,
                tool_supports_dry_run=rule.tool_supports_dry_run,
            )

        if resolved.suffix.lower() not in _VISION_ALLOWED_EXTENSIONS:
            return PolicyEvaluation(
                tool_name=tool_name,
                tier=rule.tier,
                decision=PolicyDecision.DENY,
                reason=(
                    f"Unsupported image extension {resolved.suffix!r} for vision.inspect_image "
                    "(allowed: .png, .jpg, .jpeg, .webp)."
                ),
                requires_dry_run=False,
                requires_pkexec=False,
                tool_supports_dry_run=rule.tool_supports_dry_run,
            )

        screenshots_dir = (self._repo_root / "runtime" / "screenshots").resolve(strict=False)
        if resolved.is_relative_to(screenshots_dir) and resolved != screenshots_dir:
            rel_parts = resolved.relative_to(screenshots_dir).parts
            lower_name = resolved.name.lower()
            is_sensitive = any(part.startswith(".") for part in rel_parts) or any(
                fnmatch.fnmatch(lower_name, pat) for pat in _SENSITIVE_NAME_PATTERNS
            )
            if not is_sensitive:
                return None
            return PolicyEvaluation(
                tool_name=tool_name,
                tier=PolicyTier.TIER_1_LOCAL_WRITE,
                decision=PolicyDecision.REQUIRE_APPROVAL,
                reason="Sensitive or hidden image filename inside runtime/screenshots.",
                requires_dry_run=True,
                requires_pkexec=False,
                tool_supports_dry_run=True,
            )

        if level is _PathSensitivity.TIER_0_COMMON:
            return None

        return PolicyEvaluation(
            tool_name=tool_name,
            tier=PolicyTier.TIER_1_LOCAL_WRITE,
            decision=PolicyDecision.REQUIRE_APPROVAL,
            reason=f"Elevated image path requires explicit approval: {reason}",
            requires_dry_run=True,
            requires_pkexec=False,
            tool_supports_dry_run=True,
        )
