"""Thin async Python wrapper around the local agent-browser Rust CLI binary."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import os
import re
import shutil
from collections.abc import Collection, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from assistant_agent.browser.policy import (
    BrowserDomainApprovalRequiredError,
    BrowserDomainBlockedError,
    BrowserPolicyStore,
    ProfileMode,
)

if TYPE_CHECKING:
    from assistant_agent.storage.db import Database

_SESSION_NAME_RE = re.compile(r"^[\w-]+$")
_NAV_COMMANDS = frozenset({"open", "goto", "navigate"})

_DEFAULT_REPO_ROOT = Path(__file__).resolve().parents[4]


class AgentBrowserError(RuntimeError):
    """Base error raised when an agent-browser CLI invocation fails."""

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        raw_response: Any = None,
        stderr: str = "",
        returncode: int | None = None,
    ) -> None:
        self.code = code
        self.message = message
        self.raw_response = raw_response
        self.stderr = stderr
        self.returncode = returncode
        super().__init__(message)


class AgentBrowserNotFoundError(FileNotFoundError):
    """Raised when the local agent-browser binary cannot be located."""


class ChromeExecutableNotFoundError(FileNotFoundError):
    """Raised when the system Google Chrome / Chromium executable cannot be located."""


class BrowserCoveredElementError(AgentBrowserError):
    """Raised when a click/check target is obscured by another element."""


class BrowserStaleRefError(AgentBrowserError):
    """Raised when an @eN element ref is stale or belongs to an unloaded document."""


class BrowserElementStateError(AgentBrowserError):
    """Raised when an element cannot accept the action (disabled, readonly, hidden, etc.)."""


class BrowserTimeoutError(AgentBrowserError):
    """Raised when an agent-browser command or wait exceeds its timeout."""


def resolve_agent_browser_binary(
    binary_path: Path | str | None = None,
    *,
    repo_root: Path | str | None = None,
) -> Path:
    """Locate the native agent-browser binary under runtime/tools/agent-browser."""
    if binary_path is not None:
        candidate = Path(binary_path)
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate
        raise AgentBrowserNotFoundError(
            f"Configured agent-browser binary not found or not executable: {candidate}"
        )

    root = Path(repo_root) if repo_root is not None else _DEFAULT_REPO_ROOT
    tools_root = root / "runtime" / "tools" / "agent-browser"
    candidates = (
        tools_root
        / "node_modules"
        / "@agent-browser"
        / "cli-linux-x64-gnu"
        / "bin"
        / "agent-browser",
        tools_root / "node_modules" / "agent-browser" / "bin" / "agent-browser-linux-x64",
        tools_root / "node_modules" / ".bin" / "agent-browser",
    )
    for candidate in candidates:
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate
    raise AgentBrowserNotFoundError(
        "agent-browser binary not found in runtime/tools/agent-browser. "
        "Install locally with `npm install --prefix runtime/tools/agent-browser agent-browser`."
    )


def resolve_chrome_executable(chrome_executable: Path | str | None = None) -> Path:
    """Locate the Fedora system Google Chrome (or Chromium) executable without downloading."""
    candidates: list[str | Path] = []
    if chrome_executable is not None:
        candidates.append(chrome_executable)
    env_chrome = os.environ.get("AGENT_BROWSER_EXECUTABLE_PATH", "").strip()
    if env_chrome:
        candidates.append(env_chrome)
    for name in ("google-chrome-stable", "google-chrome", "chromium", "chromium-browser"):
        found = shutil.which(name)
        if found:
            candidates.append(found)
    candidates.extend(
        (
            "/usr/bin/google-chrome-stable",
            "/usr/bin/google-chrome",
            "/opt/google/chrome/google-chrome",
        )
    )

    for raw in candidates:
        path = Path(raw)
        if path.is_file() and os.access(path, os.X_OK):
            return path

    raise ChromeExecutableNotFoundError(
        "System Google Chrome binary not found. Checked AGENT_BROWSER_EXECUTABLE_PATH, "
        "google-chrome-stable, google-chrome, chromium, and /usr/bin/google-chrome*."
    )


def apply_snapshot_delta(
    baseline_tree: str | None,
    baseline_refs: Mapping[str, Any] | None,
    delta_payload: Mapping[str, Any],
) -> tuple[str, dict[str, Any]]:
    """Apply an agent-browser delta snapshot payload onto a previous baseline tree and refs."""
    kind = str(delta_payload.get("kind") or "full")
    if kind == "full":
        tree = str(delta_payload.get("tree") or "")
        refs = dict(delta_payload.get("refs") or {})
        return tree, refs

    if kind == "unchanged":
        return (baseline_tree or "", dict(baseline_refs or {}))

    if kind == "delta":
        if baseline_tree is None:
            raise ValueError("Cannot apply delta snapshot without an existing baseline tree")
        refs = dict(baseline_refs or {})
        changes = delta_payload.get("changes") or {}
        if isinstance(changes, Mapping):
            for ref_id in changes.get("remove") or []:
                refs.pop(str(ref_id), None)
            for section in ("add", "replace"):
                entries = changes.get(section)
                if isinstance(entries, Mapping):
                    for ref_id, meta in entries.items():
                        refs[str(ref_id)] = meta

        tree_change = delta_payload.get("treeChange") or {}
        prev_lines = baseline_tree.split("\n") if baseline_tree else []
        start_line = int(tree_change.get("startLine", 0))
        delete_count = int(tree_change.get("deleteCount", 0))
        insert_lines = [str(line) for line in (tree_change.get("lines") or [])]
        merged_lines = (
            prev_lines[:start_line] + insert_lines + prev_lines[start_line + delete_count :]
        )
        return "\n".join(merged_lines), refs

    raise ValueError(f"Unsupported snapshot payload kind: {kind!r}")


def _classify_cli_error(
    message: str,
    *,
    code: str | None = None,
    raw_response: Any = None,
    stderr: str = "",
    returncode: int | None = None,
) -> AgentBrowserError:
    low = message.lower()
    norm_code = (code or "").lower()
    if "covered by" in low or norm_code in {"covered", "element_covered"}:
        return BrowserCoveredElementError(
            message, code=code, raw_response=raw_response, stderr=stderr, returncode=returncode
        )
    if (
        "no longer loaded" in low
        or "unknown ref" in low
        or "stale" in low
        or norm_code in {"stale_ref", "unknown_ref"}
    ):
        return BrowserStaleRefError(
            message, code=code, raw_response=raw_response, stderr=stderr, returncode=returncode
        )
    if norm_code in {
        "read_only",
        "disabled",
        "not_editable",
        "not_file_input",
        "file_not_found",
        "option_not_found",
        "ambiguous",
        "not_multiple",
        "malformed_value",
    } or any(
        hint in low
        for hint in ("outside the viewport", "element is hidden", "is disabled", "readonly")
    ):
        return BrowserElementStateError(
            message, code=code, raw_response=raw_response, stderr=stderr, returncode=returncode
        )
    if "timed out" in low or "timeout" in low or norm_code == "timeout":
        return BrowserTimeoutError(
            message, code=code, raw_response=raw_response, stderr=stderr, returncode=returncode
        )
    return AgentBrowserError(
        message, code=code, raw_response=raw_response, stderr=stderr, returncode=returncode
    )


class AgentBrowserClient:
    """Async wrapper for agent-browser CLI with domain policy, session locking, and watchdog."""

    def __init__(
        self,
        *,
        session_name: str = "browser_agent",
        policy_store: BrowserPolicyStore | None = None,
        db: Database | None = None,
        binary_path: Path | str | None = None,
        chrome_executable: Path | str | None = None,
        profile_dir: Path | str | None = None,
        profile_mode: ProfileMode | None = None,
        headless: bool | None = None,
        idle_close_seconds: int | None = None,
        content_boundaries: bool = True,
        max_output: int = 24000,
        smooth_scrolling: bool = False,
        command_timeout_seconds: float = 60.0,
        repo_root: Path | str | None = None,
        run_allowed_domains: Collection[str] | None = None,
    ) -> None:
        if not session_name or not _SESSION_NAME_RE.match(session_name):
            raise ValueError(
                f"Invalid session_name {session_name!r}: must match letters/digits/_/- only"
            )
        self.session_name = session_name
        self.policy_store = policy_store
        self.db = db
        self.repo_root = Path(repo_root) if repo_root is not None else _DEFAULT_REPO_ROOT
        self.binary_path = resolve_agent_browser_binary(binary_path, repo_root=self.repo_root)
        self.chrome_executable = resolve_chrome_executable(chrome_executable)
        self._explicit_profile_mode = profile_mode
        self._explicit_headless = headless
        self._explicit_idle_close_seconds = idle_close_seconds
        self.profile_dir = (
            Path(profile_dir)
            if profile_dir is not None
            else (self.repo_root / "runtime" / "browser-profiles" / session_name)
        )
        self.content_boundaries = content_boundaries
        self.max_output = max_output
        self.smooth_scrolling = smooth_scrolling
        self.command_timeout_seconds = command_timeout_seconds
        self.run_allowed_domains: set[str] = set(run_allowed_domains or ())

        self._lock = asyncio.Lock()
        self._active = False
        self._watchdog_task: asyncio.Task[None] | None = None
        self._last_snapshot_tree: str | None = None
        self._last_snapshot_refs: dict[str, Any] | None = None
        self._last_snapshot_revision: int | None = None

    @property
    def effective_headless(self) -> bool:
        """Return active headless setting (explicit override or policy store default)."""
        if self._explicit_headless is not None:
            return self._explicit_headless
        if self.policy_store is not None:
            return self.policy_store.get().headless
        return False

    @property
    def effective_profile_mode(self) -> ProfileMode:
        """Return active profile mode ('isolated' or 'attach')."""
        if self._explicit_profile_mode is not None:
            return self._explicit_profile_mode
        if self.policy_store is not None:
            return self.policy_store.get().profile_mode
        return "isolated"

    @property
    def effective_idle_close_seconds(self) -> int:
        """Return active idle close timeout in seconds (0 disables)."""
        if self._explicit_idle_close_seconds is not None:
            return max(0, int(self._explicit_idle_close_seconds))
        if self.policy_store is not None:
            return self.policy_store.get().idle_close_seconds
        return 300

    def _build_global_flags(self, *, observe: bool = False) -> list[str]:
        flags: list[str] = ["--json", "--session", self.session_name]
        mode = self.effective_profile_mode
        if mode == "attach":
            flags.append("--auto-connect")
        else:
            self.profile_dir.mkdir(parents=True, exist_ok=True)
            flags.extend(
                [
                    "--executable-path",
                    str(self.chrome_executable),
                    "--profile",
                    str(self.profile_dir),
                ]
            )
        if self.effective_headless:
            flags.extend(["--headed", "false"])
        else:
            flags.append("--headed")
        if self.content_boundaries:
            flags.append("--content-boundaries")
        if self.max_output > 0:
            flags.extend(["--max-output", str(self.max_output)])
        flags.extend(["--smooth-scrolling", "true" if self.smooth_scrolling else "false"])
        idle_s = self.effective_idle_close_seconds
        if idle_s > 0:
            flags.extend(["--idle-timeout", f"{idle_s}s"])
        if observe:
            flags.append("--observe")
        return flags

    def _build_env(self, extra_env: Mapping[str, str] | None = None) -> dict[str, str]:
        env = dict(os.environ)
        env["AGENT_BROWSER_NO_VERSION_CHECK"] = "1"
        env["AGENT_BROWSER_HEADED"] = "0" if self.effective_headless else "1"
        env["AGENT_BROWSER_SMOOTH_SCROLLING"] = "1" if self.smooth_scrolling else "0"
        if extra_env:
            env.update(extra_env)
        return env

    def _cancel_watchdog(self) -> None:
        task = self._watchdog_task
        self._watchdog_task = None
        if task is not None and not task.done():
            task.cancel()

    def _touch_watchdog(self) -> None:
        self._cancel_watchdog()
        idle_s = self.effective_idle_close_seconds
        if idle_s <= 0 or not self._active:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return

        async def _watchdog_coro() -> None:
            try:
                await asyncio.sleep(idle_s)
                if self._active:
                    await self.close()
            except asyncio.CancelledError:
                return

        self._watchdog_task = loop.create_task(_watchdog_coro())

    async def aclose(self) -> bool:
        """Close any active browser session and cancel the idle watchdog."""
        self._cancel_watchdog()
        if self._active:
            return await self.close()
        return True

    async def _run_raw(
        self,
        command_args: Sequence[str],
        *,
        observe: bool = False,
        stdin_bytes: bytes | None = None,
        extra_env: Mapping[str, str] | None = None,
        timeout_seconds: float | None = None,
        mark_active: bool = True,
    ) -> Any:
        cmd = [str(self.binary_path), *self._build_global_flags(observe=observe), *command_args]
        env = self._build_env(extra_env)
        timeout = timeout_seconds or self.command_timeout_seconds

        stdin_mode = (
            asyncio.subprocess.PIPE if stdin_bytes is not None else asyncio.subprocess.DEVNULL
        )
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdin=stdin_mode,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
        )
        try:
            stdout_b, stderr_b = await asyncio.wait_for(
                proc.communicate(input=stdin_bytes),
                timeout=timeout,
            )
        except TimeoutError as exc:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            await proc.wait()
            raise BrowserTimeoutError(
                f"agent-browser command timed out after {timeout:.1f}s: {command_args[0]}",
                code="timeout",
            ) from exc

        stdout_text = stdout_b.decode("utf-8", errors="replace").strip()
        stderr_text = stderr_b.decode("utf-8", errors="replace").strip()

        parsed: Any = None
        if stdout_text:
            try:
                parsed = json.loads(stdout_text)
            except json.JSONDecodeError:
                # Fallback if multiple JSON lines or trailing warning text appeared
                last_line = stdout_text.splitlines()[-1].strip()
                try:
                    parsed = json.loads(last_line)
                except json.JSONDecodeError as exc:
                    raise AgentBrowserError(
                        f"Invalid JSON from agent-browser ({command_args[0]}): "
                        f"{stdout_text[:300]} | stderr={stderr_text[:300]}",
                        stderr=stderr_text,
                        returncode=proc.returncode,
                    ) from exc

        if isinstance(parsed, Mapping):
            if not parsed.get("success", False):
                err_msg = str(
                    parsed.get("error")
                    or stderr_text
                    or f"agent-browser command failed: {command_args[0]}"
                )
                code = parsed.get("code")
                raise _classify_cli_error(
                    err_msg,
                    code=str(code) if code is not None else None,
                    raw_response=parsed,
                    stderr=stderr_text,
                    returncode=proc.returncode,
                )
            if mark_active:
                self._active = True
                self._touch_watchdog()
            return parsed.get("data")

        if isinstance(parsed, list):
            if mark_active:
                self._active = True
                self._touch_watchdog()
            return parsed

        if proc.returncode != 0:
            raise AgentBrowserError(
                stderr_text or f"agent-browser exited with code {proc.returncode}",
                stderr=stderr_text,
                returncode=proc.returncode,
            )
        return parsed

    def _evaluate_policy(
        self,
        url: str,
        *,
        run_allowed_domains: Collection[str] | None = None,
    ) -> tuple[str, str]:
        if self.policy_store is None:
            return ("allowed", "")
        combined_run_domains = set(self.run_allowed_domains)
        if run_allowed_domains:
            combined_run_domains.update(run_allowed_domains)
        decision = self.policy_store.evaluate_url(url, run_allowed_domains=combined_run_domains)
        if decision.decision == "blocked":
            raise BrowserDomainBlockedError(url, decision.domain, decision.reason)
        if decision.decision == "needs_approval":
            raise BrowserDomainApprovalRequiredError(url, decision.domain, decision.reason)
        return (decision.decision, decision.domain)

    def _record_visit(self, domain: str, url: str, decision: str) -> None:
        if self.db is None or not domain or domain == "about:blank":
            return
        self.db.record_domain_visit(
            domain=domain,
            url=url,
            mode=self.effective_profile_mode,
            decision=decision,
        )

    def _merge_observation_snapshot(self, payload: Any) -> None:
        if not isinstance(payload, Mapping):
            return
        obs = payload.get("observation")
        if not isinstance(obs, Mapping):
            return
        snap = obs.get("snapshot")
        if not isinstance(snap, Mapping):
            return
        with contextlib.suppress(ValueError):
            tree, refs = apply_snapshot_delta(
                self._last_snapshot_tree,
                self._last_snapshot_refs,
                snap,
            )
            self._last_snapshot_tree = tree
            self._last_snapshot_refs = refs
            rev = snap.get("revision")
            if rev is not None:
                self._last_snapshot_revision = int(rev)

    async def _enforce_post_action_url(
        self,
        candidate_url: str | None,
        *,
        run_allowed_domains: Collection[str] | None = None,
        record_visit: bool = False,
    ) -> str | None:
        if self.policy_store is None:
            return candidate_url
        url = candidate_url
        if not url:
            url_data = await self._run_raw(["get", "url"])
            if isinstance(url_data, Mapping):
                url = str(url_data.get("url") or "")
        if not url:
            return None

        combined_run_domains = set(self.run_allowed_domains)
        if run_allowed_domains:
            combined_run_domains.update(run_allowed_domains)
        decision = self.policy_store.evaluate_url(url, run_allowed_domains=combined_run_domains)
        if decision.decision != "allowed":
            # Immediately neutralize the redirected tab so the browser does not remain on a
            # disallowed or blocklisted destination.
            with contextlib.suppress(Exception):
                await self._run_raw(["open", "--", "about:blank"], mark_active=True)
            if decision.domain and self.db is not None:
                self._record_visit(decision.domain, url, decision.decision)
            if decision.decision == "blocked":
                raise BrowserDomainBlockedError(url, decision.domain, decision.reason)
            raise BrowserDomainApprovalRequiredError(url, decision.domain, decision.reason)

        if record_visit and decision.domain:
            self._record_visit(decision.domain, url, decision.decision)
        return url

    async def open(
        self,
        url: str = "about:blank",
        *,
        run_allowed_domains: Collection[str] | None = None,
        timeout_ms: int | None = None,
        wait_until: Literal["load", "domcontentloaded"] = "load",
    ) -> dict[str, Any]:
        """Navigate to URL after pre-navigation domain policy check; enforce post-redirect."""
        self._evaluate_policy(url, run_allowed_domains=run_allowed_domains)
        extra_env = (
            {"AGENT_BROWSER_DEFAULT_TIMEOUT": str(timeout_ms)} if timeout_ms is not None else None
        )
        is_blank = url.strip().lower() == "about:blank"

        async def _js_navigate_and_wait() -> dict[str, Any]:
            js_expr = f"window.location.assign({json.dumps(url)});"
            encoded = base64.b64encode(js_expr.encode("utf-8")).decode("ascii")
            await self._run_raw(["eval", "-b", encoded], extra_env=extra_env)
            await self._run_raw(["wait", "--load", "domcontentloaded"], extra_env=extra_env)
            url_data = await self._run_raw(["get", "url"])
            title_data = await self._run_raw(["get", "title"])
            return {
                "url": str(url_data.get("url") or "") if isinstance(url_data, Mapping) else "",
                "title": (
                    str(title_data.get("title") or "") if isinstance(title_data, Mapping) else ""
                ),
            }

        async with self._lock:
            # Cold-launching Chrome directly onto heavy SPAs can race CDP's navigation-start
            # event in agent-browser; warming up on about:blank avoids the launch race.
            if not self._active and not is_blank:
                await self._run_raw(["open", "--", "about:blank"], extra_env=extra_env)

            data: Any
            if is_blank:
                data = await self._run_raw(["open", "--", url], extra_env=extra_env)
            elif wait_until == "domcontentloaded":
                data = await _js_navigate_and_wait()
            else:
                try:
                    data = await self._run_raw(["open", "--", url], extra_env=extra_env)
                except BrowserTimeoutError as exc:
                    low = exc.message.lower()
                    if "waiting for the page to start navigating" in low:
                        await self._run_raw(["open", "--", "about:blank"], extra_env=extra_env)
                        data = await _js_navigate_and_wait()
                    elif "waiting for load state" in low:
                        url_data = await self._run_raw(["get", "url"])
                        cur_url = (
                            str(url_data.get("url") or "") if isinstance(url_data, Mapping) else ""
                        )
                        if not cur_url or cur_url.lower() == "about:blank":
                            raise
                        with contextlib.suppress(BrowserTimeoutError):
                            await self._run_raw(
                                ["wait", "--load", "domcontentloaded"],
                                extra_env=extra_env,
                            )
                        title_data = await self._run_raw(["get", "title"])
                        data = {
                            "url": cur_url,
                            "title": (
                                str(title_data.get("title") or "")
                                if isinstance(title_data, Mapping)
                                else ""
                            ),
                            "load_timed_out": True,
                        }
                    else:
                        raise

            final_url = str(data.get("url") or "") if isinstance(data, Mapping) else ""
            await self._enforce_post_action_url(
                final_url or url,
                run_allowed_domains=run_allowed_domains,
                record_visit=True,
            )
            self._last_snapshot_tree = None
            self._last_snapshot_refs = None
            self._last_snapshot_revision = None
            return dict(data) if isinstance(data, Mapping) else {"raw": data}

    async def snapshot(
        self,
        *,
        interactive: bool = True,
        compact: bool = True,
        depth: int | None = None,
        selector: str | None = None,
        delta: bool = False,
        full: bool = False,
    ) -> dict[str, Any]:
        """Capture an accessibility tree snapshot (full or delta with local baseline merge)."""
        args: list[str] = ["snapshot"]
        if interactive:
            args.append("-i")
        if compact:
            args.append("-c")
        if depth is not None:
            args.extend(["-d", str(depth)])
        if selector is not None:
            args.extend(["-s", selector])
        if delta:
            args.append("--delta")
            if full or self._last_snapshot_tree is None:
                args.append("--full")

        async with self._lock:
            data = await self._run_raw(args)
            if not isinstance(data, Mapping):
                return {"raw": data}
            result = dict(data)
            if delta and isinstance(result.get("snapshot"), Mapping):
                snap_obj = result["snapshot"]
                tree, refs = apply_snapshot_delta(
                    self._last_snapshot_tree,
                    self._last_snapshot_refs,
                    snap_obj,
                )
                self._last_snapshot_tree = tree
                self._last_snapshot_refs = refs
                if snap_obj.get("revision") is not None:
                    self._last_snapshot_revision = int(snap_obj["revision"])
                result["resolvedTree"] = tree
                result["resolvedRefs"] = refs
            else:
                self._last_snapshot_tree = str(result.get("snapshot") or "")
                self._last_snapshot_refs = dict(result.get("refs") or {})
            return result

    async def read(
        self,
        url: str | None = None,
        *,
        raw: bool = False,
        require_md: bool = False,
        outline: bool = False,
        filter_text: str | None = None,
        timeout_ms: int | None = None,
        run_allowed_domains: Collection[str] | None = None,
    ) -> dict[str, Any]:
        """Extract clean Markdown/text from the active tab or an explicit URL."""
        if url is not None:
            self._evaluate_policy(url, run_allowed_domains=run_allowed_domains)
        args: list[str] = ["read"]
        if url is not None:
            args.append(url)
        if raw:
            args.append("--raw")
        if require_md:
            args.append("--require-md")
        if outline:
            args.append("--outline")
        if filter_text is not None:
            args.extend(["--filter", filter_text])
        if timeout_ms is not None:
            args.extend(["--timeout", str(timeout_ms)])

        async with self._lock:
            data = await self._run_raw(args, mark_active=(url is None and self._active))
            if not isinstance(data, Mapping):
                return {"raw": data}
            if url is not None:
                final_url = str(data.get("finalUrl") or data.get("url") or url)
                _, domain = self._evaluate_policy(
                    final_url, run_allowed_domains=run_allowed_domains
                )
                if domain:
                    self._record_visit(domain, final_url, "allowed")
            return dict(data)

    async def click(
        self,
        ref_or_selector: str,
        *,
        observe: bool = True,
        button: Literal["left", "right", "middle", "back", "forward"] | None = None,
        modifiers: str | None = None,
        new_tab: bool = False,
        human: bool = False,
        run_allowed_domains: Collection[str] | None = None,
    ) -> dict[str, Any]:
        """Click an element by @ref or selector, checking for cross-domain redirects."""
        args: list[str] = ["click"]
        if button is not None:
            args.extend(["--button", button])
        if modifiers is not None:
            args.extend(["--modifiers", modifiers])
        if new_tab:
            args.append("--new-tab")
        if human:
            args.append("--human")
        args.extend(["--", ref_or_selector])

        async with self._lock:
            data = await self._run_raw(args, observe=observe)
            self._merge_observation_snapshot(data)
            obs_origin = (
                str(data.get("observation", {}).get("origin") or "")
                if isinstance(data, Mapping) and isinstance(data.get("observation"), Mapping)
                else None
            )
            await self._enforce_post_action_url(
                obs_origin or None,
                run_allowed_domains=run_allowed_domains,
                record_visit=True,
            )
            return dict(data) if isinstance(data, Mapping) else {"raw": data}

    async def fill(
        self,
        ref_or_selector: str,
        text: str,
        *,
        observe: bool = True,
    ) -> dict[str, Any]:
        """Clear and fill an input element using `--` literal separation."""
        async with self._lock:
            data = await self._run_raw(["fill", ref_or_selector, "--", text], observe=observe)
            self._merge_observation_snapshot(data)
            return dict(data) if isinstance(data, Mapping) else {"raw": data}

    async def type_text(
        self,
        ref_or_selector: str,
        text: str,
        *,
        observe: bool = True,
        clear: bool = False,
        delay_ms: int | None = None,
    ) -> dict[str, Any]:
        """Type text character by character into an element."""
        args: list[str] = ["type", ref_or_selector]
        if clear:
            args.append("--clear")
        if delay_ms is not None:
            args.extend(["--delay", str(delay_ms)])
        args.extend(["--", text])
        async with self._lock:
            data = await self._run_raw(args, observe=observe)
            self._merge_observation_snapshot(data)
            return dict(data) if isinstance(data, Mapping) else {"raw": data}

    async def press(self, key: str, *, observe: bool = True) -> dict[str, Any]:
        """Press a key or key combination (e.g. Enter, Control+a)."""
        async with self._lock:
            data = await self._run_raw(["press", "--", key], observe=observe)
            self._merge_observation_snapshot(data)
            return dict(data) if isinstance(data, Mapping) else {"raw": data}

    async def select(
        self,
        ref_or_selector: str,
        value: str | Sequence[str],
        *,
        by: Literal["value", "label"] | None = None,
        observe: bool = True,
    ) -> dict[str, Any]:
        """Select one or more options in a native select or ARIA combobox."""
        values = [value] if isinstance(value, str) else list(value)
        if not values:
            raise ValueError("select requires at least one value")
        args: list[str] = ["select", ref_or_selector]
        if by is not None:
            args.extend(["--by", by])
        args.append("--")
        args.extend(values)
        async with self._lock:
            data = await self._run_raw(args, observe=observe)
            self._merge_observation_snapshot(data)
            return dict(data) if isinstance(data, Mapping) else {"raw": data}

    async def hover(self, ref_or_selector: str, *, observe: bool = False) -> dict[str, Any]:
        """Move pointer to hover over an element."""
        async with self._lock:
            data = await self._run_raw(["hover", "--", ref_or_selector], observe=observe)
            self._merge_observation_snapshot(data)
            return dict(data) if isinstance(data, Mapping) else {"raw": data}

    async def scroll(
        self,
        direction: Literal["up", "down", "left", "right"] = "down",
        *,
        pixels: int | None = None,
        selector: str | None = None,
    ) -> dict[str, Any]:
        """Scroll the active frame or a scrollable selector container."""
        args: list[str] = ["scroll"]
        if selector is not None:
            args.extend(["-s", selector])
        args.extend(["--", direction])
        if pixels is not None:
            args.append(str(pixels))
        async with self._lock:
            data = await self._run_raw(args)
            return dict(data) if isinstance(data, Mapping) else {"raw": data}

    async def upload(
        self,
        ref_or_selector: str,
        files: str | Path | Sequence[str | Path],
    ) -> dict[str, Any]:
        """Upload one or more files into a file input element."""
        file_list = [files] if isinstance(files, (str, Path)) else list(files)
        if not file_list:
            raise ValueError("upload requires at least one file path")
        args: list[str] = ["upload", "--", ref_or_selector, *(str(f) for f in file_list)]
        async with self._lock:
            data = await self._run_raw(args)
            return dict(data) if isinstance(data, Mapping) else {"raw": data}

    async def batch(
        self,
        steps: Sequence[Sequence[str]],
        *,
        bail: bool = True,
        observe: bool = True,
        omit_command: bool = False,
        run_allowed_domains: Collection[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Execute multiple commands sequentially via batch stdin JSON mode."""
        step_list = [[str(tok) for tok in step] for step in steps]
        for step in step_list:
            if not step:
                continue
            cmd = step[0].lower()
            if cmd in _NAV_COMMANDS and len(step) >= 2:
                target = step[-1] if step[-2] == "--" else step[1]
                self._evaluate_policy(target, run_allowed_domains=run_allowed_domains)
            elif cmd == "read" and len(step) >= 2 and not step[1].startswith("-"):
                self._evaluate_policy(step[1], run_allowed_domains=run_allowed_domains)

        args: list[str] = ["batch"]
        if bail:
            args.append("--bail")
        if omit_command:
            args.append("--omit-command")
        stdin_bytes = json.dumps(step_list).encode("utf-8")

        async with self._lock:
            rows = await self._run_raw(args, observe=observe, stdin_bytes=stdin_bytes)
            if not isinstance(rows, list):
                raise AgentBrowserError(f"Expected list response from batch, got {type(rows)}")
            results = [dict(row) if isinstance(row, Mapping) else {"raw": row} for row in rows]
            for row in results:
                res = row.get("result")
                if isinstance(res, Mapping):
                    self._merge_observation_snapshot(res)
                if not row.get("success", False):
                    err = str(row.get("error") or "batch step failed")
                    if bail:
                        raise _classify_cli_error(err, raw_response=results)
            await self._enforce_post_action_url(
                None, run_allowed_domains=run_allowed_domains, record_visit=True
            )
            return results

    async def wait(
        self,
        *,
        selector: str | None = None,
        text: str | None = None,
        url: str | None = None,
        load: Literal["load", "domcontentloaded", "networkidle"] | None = None,
        fn: str | None = None,
        ms: int | None = None,
        state: Literal["visible", "hidden", "attached", "detached"] | None = None,
        timeout_ms: int = 15000,
    ) -> dict[str, Any]:
        """Wait for an element, text, URL pattern, load state, JS predicate, or delay."""
        modes = [x is not None for x in (selector, text, url, load, fn, ms)]
        if sum(modes) != 1:
            raise ValueError("wait requires exactly one of selector, text, url, load, fn, or ms")

        args: list[str] = ["wait"]
        if selector is not None:
            if state is not None:
                args.extend(["--state", state])
            args.append(selector)
        elif text is not None:
            args.extend(["--text", text])
        elif url is not None:
            args.extend(["--url", url])
        elif load is not None:
            args.extend(["--load", load])
        elif fn is not None:
            args.extend(["--fn", fn])
        elif ms is not None:
            args.append(str(ms))

        extra_env = {"AGENT_BROWSER_DEFAULT_TIMEOUT": str(timeout_ms)}
        timeout_s = max(self.command_timeout_seconds, (timeout_ms / 1000.0) + 10.0)
        async with self._lock:
            data = await self._run_raw(args, extra_env=extra_env, timeout_seconds=timeout_s)
            return dict(data) if isinstance(data, Mapping) else {"raw": data}

    async def tabs(
        self,
        action: Literal["list", "new", "switch", "close", "keep"] = "list",
        *,
        target: str | None = None,
        url: str | None = None,
        label: str | None = None,
        keep_mode: Literal["live", "throttled", "frozen"] | None = None,
        run_allowed_domains: Collection[str] | None = None,
    ) -> dict[str, Any]:
        """Manage browser tabs (list, new, switch, close, keep)."""
        args: list[str] = ["tab"]
        if action == "list":
            args.append("list")
        elif action == "new":
            if url is not None:
                self._evaluate_policy(url, run_allowed_domains=run_allowed_domains)
            args.append("new")
            if label is not None:
                args.extend(["--label", label])
            if url is not None:
                args.extend(["--", url])
        elif action == "switch":
            if not target:
                raise ValueError("tabs(action='switch') requires target")
            args.extend(["--", target])
        elif action == "close":
            args.append("close")
            if target is not None:
                args.extend(["--", target])
        elif action == "keep":
            if keep_mode is None:
                raise ValueError("tabs(action='keep') requires keep_mode")
            args.extend(["keep", keep_mode])
            if target is not None:
                args.extend(["--", target])
        else:
            raise ValueError(f"Unknown tab action: {action!r}")

        async with self._lock:
            data = await self._run_raw(args)
            if action in {"new", "switch", "close"}:
                candidate = (
                    str(data.get("url") or "")
                    if isinstance(data, Mapping) and data.get("url")
                    else None
                )
                await self._enforce_post_action_url(
                    candidate,
                    run_allowed_domains=run_allowed_domains,
                    record_visit=(action == "new" and url is not None),
                )
            return dict(data) if isinstance(data, Mapping) else {"raw": data}

    async def screenshot(
        self,
        path: Path | str | None = None,
        *,
        annotate: bool = False,
        full_page: bool = False,
        selector: str | None = None,
        if_changed: bool = False,
        threshold: float | None = None,
    ) -> dict[str, Any]:
        """Capture a screenshot (optionally full-page, annotated with @eN labels, or diffed)."""
        args: list[str] = ["screenshot"]
        if full_page:
            args.append("--full")
        if annotate:
            args.append("--annotate")
        if if_changed:
            args.append("--if-changed")
        if threshold is not None:
            args.extend(["--threshold", str(threshold)])
        args.append("--")
        if selector is not None:
            args.append(selector)
        if path is not None:
            args.append(str(path))
        async with self._lock:
            data = await self._run_raw(args)
            return dict(data) if isinstance(data, Mapping) else {"raw": data}

    async def inspect(
        self,
        kind: Literal["console", "errors", "network", "a11y", "vitals", "url", "title"],
        *,
        clear: bool = False,
        filter_pattern: str | None = None,
        resource_type: str | None = None,
        method: str | None = None,
        status: str | None = None,
        tags: str | None = None,
        selector: str | None = None,
    ) -> dict[str, Any]:
        """Inspect browser diagnostics (console, errors, network, a11y, vitals, url, title)."""
        if kind == "console":
            args = ["console", *(["--clear"] if clear else [])]
        elif kind == "errors":
            args = ["errors", *(["--clear"] if clear else [])]
        elif kind == "network":
            args = ["network", "requests"]
            if clear:
                args.append("--clear")
            if filter_pattern is not None:
                args.extend(["--filter", filter_pattern])
            if resource_type is not None:
                args.extend(["--type", resource_type])
            if method is not None:
                args.extend(["--method", method])
            if status is not None:
                args.extend(["--status", status])
        elif kind == "a11y":
            args = ["a11y"]
            if tags is not None:
                args.extend(["--tags", tags])
            if selector is not None:
                args.extend(["--selector", selector])
        elif kind == "vitals":
            args = ["vitals"]
        elif kind == "url":
            args = ["get", "url"]
        elif kind == "title":
            args = ["get", "title"]
        else:
            raise ValueError(f"Unsupported inspect kind: {kind!r}")

        async with self._lock:
            data = await self._run_raw(args)
            return dict(data) if isinstance(data, Mapping) else {"raw": data}

    async def pdf(self, path: Path | str) -> dict[str, Any]:
        """Save the active page as a PDF file."""
        async with self._lock:
            data = await self._run_raw(["pdf", "--", str(path)])
            return dict(data) if isinstance(data, Mapping) else {"raw": data}

    async def eval_js(self, expression: str) -> dict[str, Any]:
        """Evaluate JavaScript in the active frame using base64 encoding."""
        encoded = base64.b64encode(expression.encode("utf-8")).decode("ascii")
        async with self._lock:
            data = await self._run_raw(["eval", "-b", encoded])
            return dict(data) if isinstance(data, Mapping) else {"raw": data}

    async def close(self, *, close_all: bool = False) -> bool:
        """Close the session browser and verify child processes are cleanly terminated."""
        self._cancel_watchdog()
        args = ["close", "--all"] if close_all else ["close"]
        async with self._lock:
            try:
                data = await self._run_raw(args, mark_active=False)
                closed = bool(data.get("closed", True)) if isinstance(data, Mapping) else True
            except AgentBrowserError as exc:
                low = exc.message.lower()
                if "no running" in low or "not running" in low or "no active" in low:
                    closed = True
                else:
                    raise
            finally:
                self._active = False
                self._last_snapshot_tree = None
                self._last_snapshot_refs = None
                self._last_snapshot_revision = None
            return closed
