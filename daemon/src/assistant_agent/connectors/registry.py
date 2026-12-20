"""Plug-and-play @ connector registry and turn-context resolvers."""

from __future__ import annotations

import asyncio
import fnmatch
import json
import logging
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from assistant_agent.documents import parse_document
from assistant_agent.memory.dlp import redact_secrets
from assistant_agent.policy import PolicyEngine
from assistant_agent.policy.engine import _classify_files_rag_path, _PathSensitivity
from assistant_agent.storage import Database

logger = logging.getLogger(__name__)

MAX_CONNECTORS_PER_TURN = 8
MAX_FILE_CONNECTOR_CHARS = 10_000
MAX_GIT_CONNECTOR_CHARS = 4_000
GIT_CONNECTOR_TIMEOUT_SECONDS = 10
_MAX_FALLBACK_TEXT_BYTES = 256 * 1024

_SENSITIVE_CONNECTOR_NAMES: tuple[str, ...] = (
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
    "*.p12",
    "*.pfx",
    "id_rsa*",
    "id_ed25519*",
    "*token*",
    "*secret*",
)
_SENSITIVE_CONNECTOR_DIRS = frozenset({".git", ".ssh", ".gnupg", ".aws", ".kube"})

_MCP_DESCRIPTIONS: dict[str, str] = {
    "fedora_sys": (
        "Prioritize Fedora 45 system diagnostics (systemd, journalctl, dnf5, disk, battery)."
    ),
    "dev_ops": "Prioritize git and rootless Podman development tools.",
    "web_search": "Prioritize live SearXNG web search and page fetching.",
    "files_rag": ("Personal documents & RAG (~/Documents, ~/Downloads, semantic search/indexing)."),
    "coding": (
        "Create project folders, scaffold/edit codebases, run build/test/dev commands, "
        "and manage local dev servers inside the bwrap sandbox."
    ),
    "browser": "Prioritize isolated agent-browser navigation, inspection, and web automation.",
    "kde_wayland": "Prioritize KDE Plasma Wayland audio, display, clipboard, and desktop tools.",
}


@dataclass(frozen=True, slots=True)
class ConnectorDescriptor:
    """Metadata describing an @-mentionable MCP or built-in connector."""

    id: str
    mention: str
    label: str
    kind: Literal["mcp", "builtin"]
    description: str
    requires_argument: bool = False
    argument_hint: str = ""
    tool_count: int = 0
    available: bool = True


@dataclass(frozen=True, slots=True)
class SlashCommandDescriptor:
    """Metadata describing a built-in / slash command."""

    name: str
    command: str
    argument_hint: str
    description: str


@dataclass(slots=True)
class ResolvedConnectorsResult:
    """Turn-scoped context blocks, extra images, warnings, and metadata."""

    context_blocks: list[str] = field(default_factory=list)
    extra_image_attachments: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    resolved_items: list[dict[str, Any]] = field(default_factory=list)
    priority_mcp_servers: list[str] = field(default_factory=list)
    preloaded_namespaces: list[str] = field(default_factory=list)


BUILTIN_SLASH_COMMANDS: tuple[SlashCommandDescriptor, ...] = (
    SlashCommandDescriptor(
        name="compact",
        command="/compact",
        argument_hint="[focus]",
        description="Compact older conversation turns into a lossless summary checkpoint.",
    ),
    SlashCommandDescriptor(
        name="browser",
        command="/browser",
        argument_hint="<task>",
        description="Run an isolated autonomous browser mission via BrowserSubagent.",
    ),
)


def _default_git_runner(cmd: list[str], *, timeout: int) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


class ConnectorRegistry:
    """Discovers connected MCP servers + built-in connectors and resolves @mentions."""

    def __init__(
        self,
        db: Database,
        policy: PolicyEngine,
        mcp_hub: Any,
        *,
        vision_inspector: Any = None,
        browser_service: Any = None,
        data_dir: Path | str = Path("data"),
        runtime_dir: Path | str = Path("runtime"),
        repo_root: Path | None = None,
        extra_secrets_provider: Callable[[], Sequence[str]] | None = None,
        git_runner: Callable[..., subprocess.CompletedProcess[str]] | None = None,
    ) -> None:
        self.db = db
        self.policy = policy
        self.mcp_hub = mcp_hub
        self.vision_inspector = vision_inspector
        self.browser_service = browser_service
        self.repo_root = (repo_root or policy._repo_root).resolve(strict=False)
        raw_data = Path(data_dir)
        if not raw_data.is_absolute():
            raw_data = self.repo_root / raw_data
        self.data_dir = raw_data.resolve(strict=False)
        raw_runtime = Path(runtime_dir)
        if not raw_runtime.is_absolute():
            raw_runtime = self.repo_root / raw_runtime
        self.runtime_dir = raw_runtime.resolve(strict=False)
        self._extra_secrets_provider = extra_secrets_provider
        self._git_runner = git_runner or _default_git_runner

    def _connected_servers(self) -> dict[str, int]:
        try:
            servers = self.mcp_hub.list_connected_servers()
            if isinstance(servers, dict):
                return {str(k): int(v) for k, v in servers.items()}
        except Exception as exc:  # pragma: no cover - defensive fallback
            logger.warning("Failed to list connected MCP servers for connectors: %s", exc)
        return {}

    def list_connectors(self) -> list[ConnectorDescriptor]:
        """Return live connected MCP server connectors followed by built-in smart connectors."""
        connected = self._connected_servers()
        items: list[ConnectorDescriptor] = []
        for server_name in sorted(connected):
            tool_count = connected[server_name]
            label = server_name.replace("_", " ").title()
            desc = _MCP_DESCRIPTIONS.get(
                server_name,
                f"Prioritize tools from the connected '{server_name}' MCP server "
                f"({tool_count} tools).",
            )
            items.append(
                ConnectorDescriptor(
                    id=server_name,
                    mention=f"@{server_name}",
                    label=label,
                    kind="mcp",
                    description=desc,
                    requires_argument=False,
                    argument_hint="",
                    tool_count=tool_count,
                    available=True,
                )
            )

        if "browser" not in connected:
            browser_ready = bool(
                self.browser_service is None or getattr(self.browser_service, "is_ready", True)
            )
            items.append(
                ConnectorDescriptor(
                    id="browser",
                    mention="@browser",
                    label="Browser",
                    kind="builtin",
                    description=_MCP_DESCRIPTIONS["browser"],
                    requires_argument=False,
                    argument_hint="",
                    tool_count=8,
                    available=browser_ready,
                )
            )

        items.extend(
            [
                ConnectorDescriptor(
                    id="data",
                    mention="@data",
                    label="Data Vault",
                    kind="builtin",
                    description=(
                        "Prioritize searching and reading files in the personal data/ vault."
                    ),
                ),
                ConnectorDescriptor(
                    id="memory",
                    mention="@memory",
                    label="Memory",
                    kind="builtin",
                    description="Prioritize recalling persistent local memories via memory.search.",
                ),
                ConnectorDescriptor(
                    id="web",
                    mention="@web",
                    label="Web Search",
                    kind="builtin",
                    description="Prioritize live local SearXNG web search and page fetching.",
                ),
                ConnectorDescriptor(
                    id="file",
                    mention="@file",
                    label="File Context",
                    kind="builtin",
                    description="Inject a PolicyEngine-checked local file (e.g. @file:README.md).",
                    requires_argument=True,
                    argument_hint="<path>",
                ),
                ConnectorDescriptor(
                    id="git",
                    mention="@git",
                    label="Git Snapshot",
                    kind="builtin",
                    description=(
                        "Inject read-only git branch, status, diff-stat, and recent commits."
                    ),
                ),
                ConnectorDescriptor(
                    id="screen",
                    mention="@screen",
                    label="Desktop Screen",
                    kind="builtin",
                    description=(
                        "Capture a fresh desktop screenshot for multimodal or vision inspection."
                    ),
                    available="kde_wayland" in connected,
                ),
            ]
        )
        return items

    def list_commands(self) -> list[SlashCommandDescriptor]:
        """Return built-in slash commands."""
        return list(BUILTIN_SLASH_COMMANDS)

    def _extra_secrets(self) -> Sequence[str]:
        if self._extra_secrets_provider is None:
            return ()
        try:
            return self._extra_secrets_provider()
        except Exception:
            return ()

    def _resolve_file_connector(self, raw_path: str) -> tuple[str | None, str | None]:
        cleaned = raw_path.strip()
        if not cleaned:
            return None, "@file requires a path argument, e.g. @file:README.md"
        if "\x00" in cleaned:
            return None, f"@file:{raw_path} blocked by policy: null byte in path"

        if cleaned == "~" or cleaned.startswith("~/"):
            rel = cleaned[2:] if cleaned.startswith("~/") else ""
            candidate = self.policy._home_dir / rel if rel else self.policy._home_dir
        else:
            p = Path(cleaned).expanduser()
            candidate = p if p.is_absolute() else (self.repo_root / p)

        resolved = candidate.resolve(strict=False)

        level, reason, _ = _classify_files_rag_path(
            str(resolved),
            home_dir=self.policy._home_dir,
            repo_root=self.repo_root,
        )
        if level is _PathSensitivity.HARD_DENY:
            return None, f"@file:{cleaned} blocked by policy: {reason}"

        if any(part in _SENSITIVE_CONNECTOR_DIRS for part in resolved.parts):
            return None, f"@file:{cleaned} blocked by policy: sensitive directory"

        lower_name = resolved.name.lower()
        for pat in _SENSITIVE_CONNECTOR_NAMES:
            if fnmatch.fnmatch(lower_name, pat):
                return None, f"@file:{cleaned} blocked by policy: sensitive filename ({pat})"

        workspace_dir = (self.runtime_dir / "workspace").resolve(strict=False)
        in_data = resolved == self.data_dir or resolved.is_relative_to(self.data_dir)
        in_workspace = resolved == workspace_dir or resolved.is_relative_to(workspace_dir)
        in_runtime = resolved == self.runtime_dir or resolved.is_relative_to(self.runtime_dir)
        in_repo = (
            resolved == self.repo_root or resolved.is_relative_to(self.repo_root)
        ) and not in_runtime
        if not (in_data or in_workspace or in_repo):
            return (
                None,
                f"@file:{cleaned} blocked by policy: path outside allowed workspace, data/, or "
                "runtime/workspace/ roots",
            )

        if not resolved.exists() or not resolved.is_file():
            return None, f"@file:{cleaned} not found"

        parsed = parse_document(resolved, max_chars=MAX_FILE_CONNECTOR_CHARS)
        text = parsed.text
        if parsed.parse_error:
            if (
                parsed.parse_error.startswith("Unsupported file type")
                and resolved.stat().st_size <= _MAX_FALLBACK_TEXT_BYTES
            ):
                try:
                    text = resolved.read_text(encoding="utf-8", errors="replace").strip()
                except OSError as exc:
                    return None, f"@file:{cleaned} unreadable: {exc}"
            else:
                return None, f"@file:{cleaned} could not be parsed: {parsed.parse_error}"

        scrubbed = redact_secrets(text[:MAX_FILE_CONNECTOR_CHARS], self._extra_secrets())
        if not scrubbed.strip():
            scrubbed = "(empty file)"
        return f"[Connector @file:{cleaned}]\n{scrubbed}", None

    def _pick_git_target(self, session_id: str) -> tuple[Path, str]:
        for repo in self.db.list_session_repos(session_id):
            cand = Path(repo.local_path).resolve(strict=False)
            if cand.is_dir():
                return cand, f"{repo.owner}/{repo.repo}"
        return self.repo_root, "workspace"

    def _run_git_snapshot(self, target_dir: Path, label: str) -> tuple[str | None, str | None]:

        cmds = (
            (
                "Branch & Status",
                [
                    "git",
                    "-C",
                    str(target_dir),
                    "-c",
                    "core.hooksPath=/dev/null",
                    "status",
                    "--short",
                    "--branch",
                ],
            ),
            (
                "Diff Stat",
                [
                    "git",
                    "-C",
                    str(target_dir),
                    "-c",
                    "core.hooksPath=/dev/null",
                    "diff",
                    "--stat",
                ],
            ),
            (
                "Recent Commits",
                [
                    "git",
                    "-C",
                    str(target_dir),
                    "-c",
                    "core.hooksPath=/dev/null",
                    "log",
                    "-n",
                    "5",
                    "--oneline",
                ],
            ),
        )
        sections: list[str] = []
        for heading, cmd in cmds:
            try:
                proc = self._git_runner(cmd, timeout=GIT_CONNECTOR_TIMEOUT_SECONDS)
            except (OSError, subprocess.TimeoutExpired) as exc:
                return None, f"@git failed ({heading}): {exc}"
            if proc.returncode != 0:
                err = (proc.stderr or proc.stdout or "git error").strip()
                return None, f"@git unavailable for {label}: {err}"
            out = (proc.stdout or "").strip() or "(none)"
            sections.append(f"{heading}:\n{out}")

        combined = redact_secrets("\n\n".join(sections), self._extra_secrets())
        if len(combined) > MAX_GIT_CONNECTOR_CHARS:
            combined = combined[:MAX_GIT_CONNECTOR_CHARS] + "\n...(truncated)"
        return f"[Connector @git Snapshot ({label})]\n{combined}", None

    async def _resolve_screen_connector(
        self,
        session_id: str,
        *,
        supports_vision: bool,
    ) -> tuple[str | None, str | None, str | None]:
        connected = self._connected_servers()
        if "kde_wayland" not in connected:
            return None, None, "@screen unavailable: kde_wayland MCP server is not connected."

        try:
            raw_res = await self.mcp_hub.call_tool(
                "kde_wayland.screenshot_capture",
                {"mode": "fullscreen", "delay_seconds": 0, "dry_run": False},
            )
        except Exception as exc:
            return None, None, f"@screen capture failed: {exc}"

        try:
            parsed = json.loads(raw_res) if isinstance(raw_res, str) else raw_res
        except ValueError:
            parsed = None

        if not isinstance(parsed, dict) or not parsed.get("ok"):
            err_msg = (
                parsed.get("error") if isinstance(parsed, dict) else str(raw_res)
            ) or "screenshot capture returned failure"
            return None, None, f"@screen failed: {err_msg}"

        shot_path = str(parsed.get("path") or "").strip()
        if not shot_path:
            return None, None, "@screen failed: screenshot path was empty"

        self.db.record_audit_event(
            session_id=session_id,
            tool_name="connector.screen",
            arguments={"path": shot_path, "supports_vision": supports_vision},
            policy_tier="tier_1_local_write",
            decision="auto_allow",
            approval_status="approved",
            approved_by="operator",
            result_summary=json.dumps({"path": shot_path}),
        )

        if supports_vision:
            block = (
                f"[Connector @screen] Captured fresh desktop screenshot ({shot_path}) "
                "and attached it directly to this multimodal turn."
            )
            return block, shot_path, None

        if self.vision_inspector is None:
            return (
                f"[Connector @screen] Captured screenshot at {shot_path}. "
                f'Call vision__inspect_image(path="{shot_path}") to inspect it.',
                None,
                None,
            )

        try:
            vision_res = await self.vision_inspector.inspect_image(
                path=shot_path,
                prompt=(
                    "Describe the current desktop screen, visible windows, "
                    "key text, and any errors concisely."
                ),
                dry_run=False,
            )
            analysis = redact_secrets(
                str(vision_res.get("analysis") or "").strip(),
                self._extra_secrets(),
            )
            block = (
                f"[Connector @screen Visual Summary]\n"
                f"Screenshot path: {shot_path}\n"
                f"{analysis or '(no analysis returned)'}\n"
                f'(You may call vision__inspect_image(path="{shot_path}") '
                "for follow-up visual questions.)"
            )
            return block, None, None
        except Exception as exc:
            return (
                f"[Connector @screen] Screenshot captured at {shot_path}, "
                f"but automatic vision summary failed ({exc}). "
                f'You may call vision__inspect_image(path="{shot_path}").',
                None,
                f"@screen vision summary warning: {exc}",
            )

    async def resolve_connectors(
        self,
        session_id: str,
        connectors: Sequence[str],
        *,
        supports_vision: bool,
    ) -> ResolvedConnectorsResult:
        """Resolve @connectors for a single turn into context blocks, images, and warnings."""
        result = ResolvedConnectorsResult()
        if not connectors:
            return result

        seen: set[str] = set()
        normalized: list[str] = []
        for raw in connectors:
            if not isinstance(raw, str):
                continue
            token = raw.strip()
            if token.startswith("@"):
                token = token[1:].strip()
            if not token or token in seen:
                continue
            seen.add(token)
            normalized.append(token)

        if len(normalized) > MAX_CONNECTORS_PER_TURN:
            dropped = len(normalized) - MAX_CONNECTORS_PER_TURN
            result.warnings.append(
                f"Connector limit ({MAX_CONNECTORS_PER_TURN}) reached; "
                f"{dropped} extra connector(s) skipped."
            )
            normalized = normalized[:MAX_CONNECTORS_PER_TURN]

        connected = self._connected_servers()

        for token in normalized:
            if token == "data":
                result.context_blocks.append(
                    "[Connector @data] Prioritize searching and reading the user's personal "
                    "data/ knowledge vault using data__search, data__list, and data__read "
                    "(strictly respecting PolicyEngine)."
                )
                if "data" not in result.preloaded_namespaces:
                    result.preloaded_namespaces.append("data")
                result.resolved_items.append({"connector": "@data", "kind": "builtin", "ok": True})
            elif token == "memory":
                result.context_blocks.append(
                    "[Connector @memory] Prioritize recalling persistent local memories "
                    "using memory__search (strictly respecting PolicyEngine)."
                )
                result.resolved_items.append(
                    {"connector": "@memory", "kind": "builtin", "ok": True}
                )
            elif token == "web":
                result.context_blocks.append(
                    "[Connector @web] Prioritize live local SearXNG web search using "
                    "web_search__web_search and web_search__fetch_page "
                    "(strictly respecting PolicyEngine DLP/SSRF guards)."
                )
                if "web_search" not in result.preloaded_namespaces:
                    result.preloaded_namespaces.append("web_search")
                result.resolved_items.append({"connector": "@web", "kind": "builtin", "ok": True})
            elif token == "file" or token.startswith("file:"):
                raw_path = token.split(":", 1)[1] if ":" in token else ""
                block, warning = self._resolve_file_connector(raw_path)
                if block is not None:
                    result.context_blocks.append(block)
                    result.resolved_items.append(
                        {"connector": f"@{token}", "kind": "builtin", "ok": True}
                    )
                if warning is not None:
                    result.warnings.append(warning)
                    result.resolved_items.append(
                        {
                            "connector": f"@{token}",
                            "kind": "builtin",
                            "ok": False,
                            "warning": warning,
                        }
                    )
            elif token == "git":
                target_dir, label = self._pick_git_target(session_id)
                block, warning = await asyncio.to_thread(self._run_git_snapshot, target_dir, label)
                if block is not None:
                    result.context_blocks.append(block)
                    result.resolved_items.append(
                        {"connector": "@git", "kind": "builtin", "ok": True}
                    )
                if warning is not None:
                    result.warnings.append(warning)
                    result.resolved_items.append(
                        {"connector": "@git", "kind": "builtin", "ok": False, "warning": warning}
                    )
            elif token == "screen":
                block, img_path, warning = await self._resolve_screen_connector(
                    session_id,
                    supports_vision=supports_vision,
                )
                if block is not None:
                    result.context_blocks.append(block)
                if img_path is not None:
                    result.extra_image_attachments.append(img_path)
                if warning is not None:
                    result.warnings.append(warning)
                result.resolved_items.append(
                    {
                        "connector": "@screen",
                        "kind": "builtin",
                        "ok": block is not None,
                        **({"warning": warning} if warning else {}),
                    }
                )
            elif token == "browser" and "browser" not in connected:
                if "browser" not in result.priority_mcp_servers:
                    result.priority_mcp_servers.append("browser")
                if "browser" not in result.preloaded_namespaces:
                    result.preloaded_namespaces.append("browser")
                result.resolved_items.append(
                    {"connector": "@browser", "kind": "builtin", "ok": True}
                )
            elif token in connected:
                if token not in result.priority_mcp_servers:
                    result.priority_mcp_servers.append(token)
                if token not in result.preloaded_namespaces:
                    result.preloaded_namespaces.append(token)
                result.resolved_items.append({"connector": f"@{token}", "kind": "mcp", "ok": True})
            else:
                warn = f"Unknown connector '@{token}' (not connected or registered)."
                result.warnings.append(warn)
                result.resolved_items.append(
                    {"connector": f"@{token}", "kind": "unknown", "ok": False, "warning": warn}
                )

        return result
