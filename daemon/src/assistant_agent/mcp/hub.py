"""MCP stdio client hub managing local isolated MCP tool servers."""

from __future__ import annotations

import asyncio
import json
import logging
import os
from collections.abc import Sequence
from contextlib import AsyncExitStack, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from .custom_registry import CustomMcpRegistry, CustomMcpServerRecord

logger = logging.getLogger(__name__)

WIRE_SEPARATOR = "__"


def normalize_tool_input_schema(schema: dict[str, Any] | None) -> dict[str, Any]:
    """Normalize an MCP/built-in JSON Schema for strict local/cloud tool calling.

    1. Inlines local `#/$defs/...` and `#/definitions/...` refs and drops `$defs`/`definitions`.
    2. Flattens Pydantic v2 nullable `anyOf: [T, {"type": "null"}]` (in either order) into `T`,
       preserving parent `description`, `default`, `title`, etc. without clobbering `T`'s core
       schema keys (`type`, `enum`, `items`, `properties`).
    3. Ensures every object schema (root and nested) has `type: "object"`, `properties` (default
       `{}`), and `additionalProperties: false` when unset, while preserving explicit dict
       `additionalProperties` maps (e.g. `{"type": "string"}`).
    """
    if not isinstance(schema, dict) or not schema:
        return {"type": "object", "properties": {}, "additionalProperties": False}

    defs: dict[str, dict[str, Any]] = {}
    for defs_key in ("definitions", "$defs"):
        raw_defs = schema.get(defs_key)
        if isinstance(raw_defs, dict):
            for name, target in raw_defs.items():
                if isinstance(name, str) and isinstance(target, dict):
                    defs[name] = target

    def _is_null_branch(branch: Any) -> bool:
        return (
            isinstance(branch, dict)
            and branch.get("type") == "null"
            and set(branch.keys()) <= {"type", "title", "description"}
        )

    def _resolve_ref_name(ref: str) -> str | None:
        if ref.startswith("#/$defs/"):
            return ref.removeprefix("#/$defs/")
        if ref.startswith("#/definitions/"):
            return ref.removeprefix("#/definitions/")
        return None

    def _normalize_node(
        node: Any,
        seen_refs: frozenset[str] = frozenset(),
        *,
        is_root: bool = False,
    ) -> Any:
        if isinstance(node, list):
            return [_normalize_node(item, seen_refs) for item in node]
        if not isinstance(node, dict):
            return node

        cur: dict[str, Any] = dict(node)
        cur.pop("$defs", None)
        cur.pop("definitions", None)

        ref = cur.get("$ref")
        if isinstance(ref, str):
            ref_name = _resolve_ref_name(ref)
            if ref_name is not None and ref_name in defs and ref_name not in seen_refs:
                merged_ref: dict[str, Any] = dict(defs[ref_name])
                for key, val in cur.items():
                    if key != "$ref":
                        merged_ref[key] = val
                return _normalize_node(
                    merged_ref,
                    seen_refs | {ref_name},
                    is_root=is_root,
                )

        if isinstance(cur.get("anyOf"), list):
            branches = [_normalize_node(branch, seen_refs) for branch in cur["anyOf"]]
            null_branches = [b for b in branches if _is_null_branch(b)]
            non_null = [b for b in branches if not _is_null_branch(b)]
            if null_branches and len(non_null) == 1 and isinstance(non_null[0], dict):
                merged: dict[str, Any] = dict(non_null[0])
                for key, val in cur.items():
                    if key == "anyOf":
                        continue
                    if key in {"type", "enum", "items", "properties"} and key in merged:
                        continue
                    merged[key] = val
                cur = merged
            else:
                cur["anyOf"] = branches

        for list_key in ("oneOf", "allOf", "prefixItems"):
            if isinstance(cur.get(list_key), list):
                cur[list_key] = [_normalize_node(item, seen_refs) for item in cur[list_key]]

        if "items" in cur:
            cur["items"] = _normalize_node(cur["items"], seen_refs)

        is_object = is_root or cur.get("type") == "object" or "properties" in cur
        if is_object:
            cur["type"] = "object"
            raw_props = cur.get("properties")
            if isinstance(raw_props, dict):
                cur["properties"] = {
                    str(k): _normalize_node(v, seen_refs) for k, v in raw_props.items()
                }

            add_props = cur.get("additionalProperties")
            if isinstance(add_props, dict):
                cur["additionalProperties"] = _normalize_node(add_props, seen_refs)
                if is_root and not isinstance(cur.get("properties"), dict):
                    cur["properties"] = {}
            else:
                if not isinstance(cur.get("properties"), dict):
                    cur["properties"] = {}
                if "additionalProperties" not in cur or cur["additionalProperties"] is None:
                    cur["additionalProperties"] = False

        return cur

    normalized = _normalize_node(schema, is_root=True)
    if not isinstance(normalized, dict):
        return {"type": "object", "properties": {}, "additionalProperties": False}
    return normalized


def canonical_to_wire_name(canonical_name: str) -> str:
    """Convert canonical policy name ('server.tool') to OpenAI wire name ('server__tool')."""
    if "." not in canonical_name:
        raise ValueError(f"Canonical tool name must be '<server>.<tool>' (got {canonical_name!r})")
    server, tool = canonical_name.split(".", 1)
    if not server or not tool or "." in tool or WIRE_SEPARATOR in server:
        raise ValueError(f"Invalid canonical tool name: {canonical_name!r}")
    return f"{server}{WIRE_SEPARATOR}{tool}"


def wire_to_canonical_name(wire_name: str) -> str:
    """Convert OpenAI wire name ('server__tool') back to canonical policy name ('server.tool')."""
    if WIRE_SEPARATOR not in wire_name:
        raise ValueError(f"Wire tool name must be '<server>__<tool>' (got {wire_name!r})")
    server, tool = wire_name.split(WIRE_SEPARATOR, 1)
    if not server or not tool or "." in server or "." in tool:
        raise ValueError(f"Invalid wire tool name: {wire_name!r}")
    return f"{server}.{tool}"


@dataclass(frozen=True, slots=True)
class MCPServerSpec:
    """Launch specification for a local stdio MCP server."""

    name: str
    command: str
    args: tuple[str, ...]
    cwd: Path | None = None
    inherit_env: bool = True
    extra_env: tuple[tuple[str, str], ...] = ()
    untrusted_output: bool = False


@dataclass(frozen=True, slots=True)
class ServerRuntimeStatus:
    """Live connection and tool discovery status for a managed MCP server."""

    name: str
    connected: bool
    tool_count: int
    tools: tuple[str, ...]
    last_error: str | None = None
    untrusted_output: bool = False


@dataclass(slots=True)
class _ManagedServerHandle:
    spec: MCPServerSpec
    task: asyncio.Task[None]
    stop_event: asyncio.Event


def custom_server_record_to_spec(rec: CustomMcpServerRecord) -> MCPServerSpec:
    """Convert a persisted CustomMcpServerRecord into a runtime MCPServerSpec."""
    return MCPServerSpec(
        name=rec.id,
        command=rec.command,
        args=tuple(rec.args),
        cwd=Path(rec.cwd) if rec.cwd else None,
        inherit_env=True,
        extra_env=tuple(sorted(rec.env.items())),
        untrusted_output=rec.untrusted_output,
    )


def _format_mcp_error(exc: BaseException, *, secret_values: Sequence[str] = ()) -> str:
    """Extract a concise non-secret error message (unwrapping TaskGroup ExceptionGroups)."""
    leaves: list[str] = []

    def _walk(err: BaseException) -> None:
        if isinstance(err, BaseExceptionGroup):
            for sub in err.exceptions:
                _walk(sub)
        else:
            msg = str(err).strip() or type(err).__name__
            leaves.append(msg)

    _walk(exc)
    rendered = "; ".join(dict.fromkeys(leaves)) or type(exc).__name__
    for secret in secret_values:
        if len(secret) >= 4 and secret in rendered:
            rendered = rendered.replace(secret, "[REDACTED]")
    if len(rendered) > 500:
        rendered = rendered[:497] + "..."
    return rendered


@dataclass(frozen=True, slots=True)
class RegisteredTool:
    """Tool metadata discovered from a connected MCP server."""

    server_name: str
    tool_name: str
    canonical_name: str
    wire_name: str
    description: str
    input_schema: dict[str, Any]


def find_repo_root() -> Path:
    """Locate the repository root containing mcp_servers/, falling back to cwd."""
    candidate = Path(__file__).resolve().parents[4]
    if (candidate / "mcp_servers").is_dir():
        return candidate
    cwd = Path.cwd()
    if (cwd / "mcp_servers").is_dir():
        return cwd
    return candidate


def resolve_google_credentials_dir(
    repo_root: Path | None = None,
    google_credentials_dir: Path | str | None = None,
) -> Path:
    """Resolve the Google credentials directory against repo_root."""
    root = repo_root if repo_root is not None else find_repo_root()
    raw_creds = (
        Path(google_credentials_dir)
        if google_credentials_dir is not None
        else Path("runtime/credentials")
    )
    return (raw_creds if raw_creds.is_absolute() else (root / raw_creds)).resolve(strict=False)


def has_enabled_google_accounts(credentials_dir: Path) -> bool:
    """Return True if google_accounts.json exists and has >= 1 enabled account."""
    accounts_path = credentials_dir / "google_accounts.json"
    if not accounts_path.is_file():
        return False
    try:
        raw = json.loads(accounts_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(raw, dict):
        return False
    accounts = raw.get("accounts")
    if not isinstance(accounts, list):
        return False
    return any(isinstance(item, dict) and bool(item.get("enabled", True)) for item in accounts)


def build_google_server_spec(
    repo_root: Path | None = None,
    *,
    google_credentials_dir: Path | str | None = None,
) -> MCPServerSpec:
    """Build the stdio MCPServerSpec for the multi-account Google Workspace server."""
    root = repo_root if repo_root is not None else find_repo_root()
    creds_dir = resolve_google_credentials_dir(root, google_credentials_dir)
    return MCPServerSpec(
        name="google",
        command=str(root / "daemon" / ".venv" / "bin" / "python"),
        args=("-m", "mcp_servers.google_workspace.server"),
        cwd=root,
        inherit_env=True,
        extra_env=(("GOOGLE_CREDENTIALS_DIR", str(creds_dir)),),
    )


def resolve_github_credentials_dir(
    repo_root: Path | None = None,
    github_credentials_dir: Path | str | None = None,
) -> Path:
    """Resolve the GitHub credentials directory against repo_root."""
    root = repo_root if repo_root is not None else find_repo_root()
    raw_creds = (
        Path(github_credentials_dir)
        if github_credentials_dir is not None
        else Path("runtime/credentials")
    )
    return (raw_creds if raw_creds.is_absolute() else (root / raw_creds)).resolve(strict=False)


def has_enabled_github_accounts(credentials_dir: Path) -> bool:
    """Return True if github_accounts.json exists and has >= 1 enabled account."""
    accounts_path = credentials_dir / "github_accounts.json"
    if not accounts_path.is_file():
        return False
    try:
        raw = json.loads(accounts_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(raw, dict):
        return False
    accounts = raw.get("accounts")
    if not isinstance(accounts, list):
        return False
    return any(isinstance(item, dict) and bool(item.get("enabled", True)) for item in accounts)


def build_github_server_spec(
    repo_root: Path | None = None,
    *,
    github_credentials_dir: Path | str | None = None,
) -> MCPServerSpec:
    """Build the stdio MCPServerSpec for the multi-account GitHub server."""
    root = repo_root if repo_root is not None else find_repo_root()
    creds_dir = resolve_github_credentials_dir(root, github_credentials_dir)
    return MCPServerSpec(
        name="github",
        command=str(root / "daemon" / ".venv" / "bin" / "python"),
        args=("-m", "mcp_servers.github_mcp.server"),
        cwd=root,
        inherit_env=True,
        extra_env=(("GITHUB_CREDENTIALS_DIR", str(creds_dir)),),
    )


def default_server_specs(
    repo_root: Path | None = None,
    *,
    google_credentials_dir: Path | str | None = None,
    google_mcp_enabled: bool = False,
    github_credentials_dir: Path | str | None = None,
    github_mcp_enabled: bool = False,
) -> tuple[MCPServerSpec, ...]:
    """Return the default local stdio MCP server specs plus opt-in connectors."""
    root = repo_root if repo_root is not None else find_repo_root()
    specs: list[MCPServerSpec] = [
        MCPServerSpec(
            name="fedora_sys",
            command=str(root / "mcp_servers" / "fedora_sys" / ".venv" / "bin" / "python"),
            args=("-m", "mcp_fedora_sys.server"),
            cwd=root / "mcp_servers" / "fedora_sys",
        ),
        MCPServerSpec(
            name="dev_ops",
            command=str(root / "mcp_servers" / "dev_ops" / ".venv" / "bin" / "python"),
            args=("-m", "mcp_dev_ops.server"),
            cwd=root / "mcp_servers" / "dev_ops",
        ),
        MCPServerSpec(
            name="web_search",
            command=str(root / "mcp_servers" / "web_search" / ".venv" / "bin" / "python"),
            args=("-m", "mcp_web_search.server"),
            cwd=root / "mcp_servers" / "web_search",
        ),
        MCPServerSpec(
            name="files_rag",
            command=str(root / "mcp_servers" / "files_rag" / ".venv" / "bin" / "python"),
            args=("-m", "mcp_files_rag.server"),
            cwd=root / "mcp_servers" / "files_rag",
        ),
        MCPServerSpec(
            name="coding",
            command=str(root / "bin" / "assistant-code"),
            args=("mcp", "--policy", str(root / "runtime" / "coding_policy.json")),
            cwd=root,
            inherit_env=True,
        ),
        MCPServerSpec(
            name="kde_wayland",
            command=str(root / "mcp_servers" / "kde_wayland" / ".venv" / "bin" / "python"),
            args=("-m", "mcp_kde_wayland.server"),
            cwd=root / "mcp_servers" / "kde_wayland",
            inherit_env=True,
        ),
    ]

    creds_dir = resolve_google_credentials_dir(root, google_credentials_dir)
    if google_mcp_enabled or has_enabled_google_accounts(creds_dir):
        specs.append(build_google_server_spec(root, google_credentials_dir=creds_dir))

    github_creds_dir = resolve_github_credentials_dir(root, github_credentials_dir)
    if github_mcp_enabled or has_enabled_github_accounts(github_creds_dir):
        specs.append(build_github_server_spec(root, github_credentials_dir=github_creds_dir))

    return tuple(specs)


class MCPHub:
    """Manages lifecycle and tool dispatch across local stdio MCP servers."""

    def __init__(
        self,
        server_specs: Sequence[MCPServerSpec] | None = None,
        *,
        custom_registry: CustomMcpRegistry | None = None,
    ) -> None:
        self._specs: tuple[MCPServerSpec, ...] = (
            tuple(server_specs) if server_specs is not None else default_server_specs()
        )
        self._builtin_names: frozenset[str] = frozenset(
            spec.name for spec in self._specs if spec.name not in {"google", "github"}
        )
        self._custom_registry = custom_registry
        self._exit_stack: AsyncExitStack | None = None
        self._sessions: dict[str, ClientSession] = {}
        self._server_tool_counts: dict[str, int] = {}
        self._server_tools: dict[str, tuple[str, ...]] = {}
        self._server_statuses: dict[str, ServerRuntimeStatus] = {}
        self._untrusted_servers: set[str] = set()
        self._tools_by_canonical: dict[str, RegisteredTool] = {}
        self._managed_handles: dict[str, _ManagedServerHandle] = {}
        self._lock = asyncio.Lock()

    def _register_discovered_tools(
        self,
        spec: MCPServerSpec,
        session: ClientSession,
        raw_tools: Sequence[Any],
    ) -> list[str]:
        """Validate and register discovered tools for a connected server."""
        staged: list[RegisteredTool] = []
        tool_names: list[str] = []
        for tool in raw_tools:
            canonical = f"{spec.name}.{tool.name}"
            wire = canonical_to_wire_name(canonical)
            staged.append(
                RegisteredTool(
                    server_name=spec.name,
                    tool_name=tool.name,
                    canonical_name=canonical,
                    wire_name=wire,
                    description=tool.description or "",
                    input_schema=normalize_tool_input_schema(
                        tool.inputSchema if isinstance(tool.inputSchema, dict) else None
                    ),
                )
            )
            tool_names.append(tool.name)

        self._sessions[spec.name] = session
        self._server_tool_counts[spec.name] = len(staged)
        self._server_tools[spec.name] = tuple(tool_names)
        if spec.untrusted_output:
            self._untrusted_servers.add(spec.name)
        else:
            self._untrusted_servers.discard(spec.name)
        for entry in staged:
            self._tools_by_canonical[entry.canonical_name] = entry
        self._server_statuses[spec.name] = ServerRuntimeStatus(
            name=spec.name,
            connected=True,
            tool_count=len(staged),
            tools=tuple(tool_names),
            last_error=None,
            untrusted_output=spec.untrusted_output,
        )
        return tool_names

    def _clear_server_tools(self, server_name: str) -> None:
        self._sessions.pop(server_name, None)
        self._server_tool_counts.pop(server_name, None)
        self._server_tools.pop(server_name, None)
        self._untrusted_servers.discard(server_name)
        stale_keys = [
            canonical
            for canonical, entry in self._tools_by_canonical.items()
            if entry.server_name == server_name
        ]
        for key in stale_keys:
            self._tools_by_canonical.pop(key, None)

    async def _run_managed_server(
        self,
        spec: MCPServerSpec,
        params: StdioServerParameters,
        ready: asyncio.Future[tuple[ClientSession, list[Any]]],
        stop_event: asyncio.Event,
    ) -> None:
        """Own stdio_client/ClientSession enter & exit inside one dedicated task."""
        try:
            async with AsyncExitStack() as stack:
                read_stream, write_stream = await stack.enter_async_context(stdio_client(params))
                session = await stack.enter_async_context(ClientSession(read_stream, write_stream))
                await session.initialize()
                tools_resp = await session.list_tools()
                if not ready.done():
                    ready.set_result((session, list(tools_resp.tools)))
                await stop_event.wait()
        except BaseException as exc:
            if not ready.done():
                ready.set_exception(exc)

    async def _disconnect_unlocked(self, server_name: str, *, clear_status: bool = False) -> None:
        self._clear_server_tools(server_name)
        handle = self._managed_handles.pop(server_name, None)
        if handle is not None:
            handle.stop_event.set()
            try:
                await asyncio.wait_for(asyncio.shield(handle.task), timeout=5.0)
            except (TimeoutError, asyncio.CancelledError):
                handle.task.cancel()
                await asyncio.gather(handle.task, return_exceptions=True)
            except Exception:
                pass
        if clear_status:
            self._server_statuses.pop(server_name, None)
        else:
            prev = self._server_statuses.get(server_name)
            self._server_statuses[server_name] = ServerRuntimeStatus(
                name=server_name,
                connected=False,
                tool_count=0,
                tools=(),
                last_error=None,
                untrusted_output=prev.untrusted_output if prev is not None else False,
            )

    async def _connect_unlocked(
        self,
        spec: MCPServerSpec,
        *,
        timeout_seconds: float = 15.0,
    ) -> ServerRuntimeStatus:
        if spec.name in self._builtin_names:
            err = f"Cannot connect custom MCP {spec.name!r}: collides with built-in server."
            status = ServerRuntimeStatus(
                name=spec.name,
                connected=False,
                tool_count=0,
                tools=(),
                last_error=err,
                untrusted_output=spec.untrusted_output,
            )
            self._server_statuses[spec.name] = status
            return status

        if spec.name in self._managed_handles:
            await self._disconnect_unlocked(spec.name, clear_status=False)

        env = dict(os.environ) if spec.inherit_env else None
        if spec.extra_env:
            env = dict(env or {})
            env.update(spec.extra_env)
        params = StdioServerParameters(
            command=spec.command,
            args=list(spec.args),
            cwd=str(spec.cwd) if spec.cwd is not None else None,
            env=env,
        )
        secret_values = [val for _, val in spec.extra_env]
        loop = asyncio.get_running_loop()
        ready: asyncio.Future[tuple[ClientSession, list[Any]]] = loop.create_future()
        stop_event = asyncio.Event()
        task = asyncio.create_task(self._run_managed_server(spec, params, ready, stop_event))

        try:
            session, raw_tools = await asyncio.wait_for(
                asyncio.shield(ready), timeout=timeout_seconds
            )
            self._register_discovered_tools(spec, session, raw_tools)
            self._managed_handles[spec.name] = _ManagedServerHandle(
                spec=spec,
                task=task,
                stop_event=stop_event,
            )
            return self._server_statuses[spec.name]
        except Exception as exc:
            stop_event.set()
            if not task.done():
                with suppress(TimeoutError):
                    await asyncio.wait_for(asyncio.shield(task), timeout=2.0)
                if not task.done():
                    task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            self._clear_server_tools(spec.name)
            err_msg = (
                f"Timed out connecting to custom MCP {spec.name!r} after {timeout_seconds:.0f}s."
                if isinstance(exc, TimeoutError)
                else _format_mcp_error(exc, secret_values=secret_values)
            )
            logger.warning("Custom MCP %r failed to connect: %s", spec.name, err_msg)
            status = ServerRuntimeStatus(
                name=spec.name,
                connected=False,
                tool_count=0,
                tools=(),
                last_error=err_msg,
                untrusted_output=spec.untrusted_output,
            )
            self._server_statuses[spec.name] = status
            return status

    async def connect_spec(
        self,
        spec: MCPServerSpec,
        *,
        timeout_seconds: float = 15.0,
    ) -> ServerRuntimeStatus:
        """Connect a single custom stdio MCP server with fault isolation."""
        async with self._lock:
            return await self._connect_unlocked(spec, timeout_seconds=timeout_seconds)

    async def disconnect_server(
        self,
        server_name: str,
        *,
        clear_status: bool = False,
    ) -> None:
        """Disconnect a dynamically managed custom MCP server."""
        if server_name in self._builtin_names:
            return
        async with self._lock:
            await self._disconnect_unlocked(server_name, clear_status=clear_status)

    async def reload_spec(
        self,
        spec: MCPServerSpec,
        *,
        timeout_seconds: float = 15.0,
    ) -> ServerRuntimeStatus:
        """Disconnect and reconnect a custom stdio MCP server atomically."""
        async with self._lock:
            if spec.name in self._managed_handles:
                await self._disconnect_unlocked(spec.name, clear_status=False)
            return await self._connect_unlocked(spec, timeout_seconds=timeout_seconds)

    async def start(self) -> None:
        """Spawn and initialize core stdio MCP servers, then fault-isolated custom MCPs."""
        if self._exit_stack is not None:
            return
        stack = AsyncExitStack()
        dynamic_specs: list[MCPServerSpec] = []
        try:
            for spec in self._specs:
                if spec.name in {"google", "github"}:
                    dynamic_specs.append(spec)
                    continue
                env = dict(os.environ) if spec.inherit_env else None
                if spec.extra_env:
                    env = dict(env or {})
                    env.update(spec.extra_env)
                params = StdioServerParameters(
                    command=spec.command,
                    args=list(spec.args),
                    cwd=str(spec.cwd) if spec.cwd is not None else None,
                    env=env,
                )
                read_stream, write_stream = await stack.enter_async_context(stdio_client(params))
                session = await stack.enter_async_context(ClientSession(read_stream, write_stream))
                await session.initialize()
                tools_resp = await session.list_tools()
                self._register_discovered_tools(spec, session, tools_resp.tools)
            self._exit_stack = stack
        except Exception:
            await stack.aclose()
            self._sessions.clear()
            self._server_tool_counts.clear()
            self._server_tools.clear()
            self._server_statuses.clear()
            self._untrusted_servers.clear()
            self._tools_by_canonical.clear()
            raise

        for dyn_spec in dynamic_specs:
            await self.connect_spec(dyn_spec)

        if self._custom_registry is not None:
            try:
                custom_records = self._custom_registry.list_servers()
            except Exception as exc:
                logger.warning("Failed to load custom MCP registry at startup: %s", exc)
                custom_records = []
            for rec in custom_records:
                if rec.enabled:
                    await self.connect_spec(custom_server_record_to_spec(rec))

    async def stop(self) -> None:
        """Shut down all MCP stdio sessions and terminate child processes."""
        async with self._lock:
            for server_name in list(self._managed_handles.keys()):
                await self._disconnect_unlocked(server_name, clear_status=True)
        if self._exit_stack is not None:
            try:
                await self._exit_stack.aclose()
            finally:
                self._exit_stack = None
        self._sessions.clear()
        self._server_tool_counts.clear()
        self._server_tools.clear()
        self._server_statuses.clear()
        self._untrusted_servers.clear()
        self._tools_by_canonical.clear()

    def list_connected_servers(self) -> dict[str, int]:
        """Return mapping of connected server name to discovered tool count."""
        return dict(self._server_tool_counts)

    def get_server_runtime_status(self, server_name: str) -> ServerRuntimeStatus | None:
        """Return live runtime status for a server, if known."""
        return self._server_statuses.get(server_name)

    def list_server_statuses(self) -> dict[str, ServerRuntimeStatus]:
        """Return runtime status snapshots keyed by server name."""
        return dict(self._server_statuses)

    def is_untrusted_server(self, server_name: str) -> bool:
        """Return True if the connected server is marked untrusted_output=True."""
        return server_name in self._untrusted_servers

    def list_openai_tools(
        self,
        allowed_canonical_names: set[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Return discovered tools formatted for OpenAI-compatible chat completions."""
        return [
            {
                "type": "function",
                "function": {
                    "name": entry.wire_name,
                    "description": entry.description,
                    "parameters": entry.input_schema,
                },
            }
            for entry in self._tools_by_canonical.values()
            if allowed_canonical_names is None or entry.canonical_name in allowed_canonical_names
        ]

    async def call_tool(self, canonical_name: str, arguments: dict[str, Any]) -> str:
        """Invoke a discovered MCP tool by canonical '<server>.<tool>' name."""
        entry = self._tools_by_canonical.get(canonical_name)
        if entry is None:
            raise KeyError(f"Tool not registered in MCPHub: {canonical_name!r}")
        session = self._sessions.get(entry.server_name)
        if session is None:
            raise RuntimeError(f"MCP server {entry.server_name!r} is not connected")

        result = await session.call_tool(entry.tool_name, arguments)
        parts: list[str] = []
        for item in result.content:
            text = getattr(item, "text", None)
            parts.append(text if isinstance(text, str) else str(item))
        rendered = "\n".join(parts)
        if result.isError:
            raise RuntimeError(rendered or f"MCP tool {canonical_name!r} returned an error")
        return rendered
