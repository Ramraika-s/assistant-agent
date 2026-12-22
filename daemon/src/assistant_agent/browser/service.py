"""Unified daemon browser service wrapping AgentBrowserClient, PolicyStore, and Subagent."""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections.abc import Collection, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from assistant_agent.agent.prompt_registry import PromptRegistry
from assistant_agent.browser.client import (
    AgentBrowserClient,
    AgentBrowserNotFoundError,
    ChromeExecutableNotFoundError,
    resolve_agent_browser_binary,
    resolve_chrome_executable,
)
from assistant_agent.browser.doctor import run_browser_doctor
from assistant_agent.browser.policy import (
    ActionGuardrails,
    BrowserDomainApprovalRequiredError,
    BrowserPolicyStore,
    ProfileMode,
    normalize_domain,
)
from assistant_agent.browser.subagent import (
    BrowserSubagent,
    BrowserSubagentResult,
    BrowserSubagentRunState,
    StepCallback,
)
from assistant_agent.config import ModelProfile
from assistant_agent.llm import LocalLLMClient
from assistant_agent.vision import VisionInspector

if TYPE_CHECKING:
    from assistant_agent.storage.db import Database

logger = logging.getLogger(__name__)


class BrowserServiceUnavailableError(RuntimeError):
    """Raised when agent-browser or system Chrome cannot be resolved on the host."""


class BrowserService:
    """Manages the daemon's unified agent-browser client, policy store, and subagent runs."""

    def __init__(
        self,
        *,
        policy_store: BrowserPolicyStore,
        db: Database | None,
        llm_client: LocalLLMClient,
        vision_inspector: VisionInspector | None = None,
        repo_root: Path,
        runtime_dir: Path,
        default_profile: ModelProfile | None = None,
        browser_client: AgentBrowserClient | None = None,
        subagent: BrowserSubagent | None = None,
        session_name: str = "browser_agent",
        prompt_registry: PromptRegistry | None = None,
    ) -> None:
        self.policy_store = policy_store
        self.db = db
        self.llm_client = llm_client
        self.vision_inspector = vision_inspector
        self.repo_root = repo_root.resolve(strict=False)
        self.runtime_dir = runtime_dir.resolve(strict=False)
        self.default_profile = default_profile
        self.session_name = session_name
        self.prompt_registry = prompt_registry

        self._client: AgentBrowserClient | None = browser_client
        self._subagent: BrowserSubagent | None = subagent
        self._init_error: str | None = None
        self._binary_path: Path | None = (
            browser_client.binary_path if browser_client is not None else None
        )
        self._chrome_path: Path | None = (
            browser_client.chrome_executable if browser_client is not None else None
        )

        if self._client is None:
            self._try_init_client()

        self._runs: dict[str, BrowserSubagentRunState] = {}
        self._active_run_id: str | None = None
        self._session_allowed_domains: dict[str, set[str]] = {}
        self._run_lock = asyncio.Lock()

    def _try_init_client(self) -> AgentBrowserClient | None:
        if self._client is not None:
            return self._client
        try:
            bin_path = resolve_agent_browser_binary(repo_root=self.repo_root)
            self._binary_path = bin_path
        except AgentBrowserNotFoundError as exc:
            self._init_error = str(exc)
            return None
        try:
            chrome_path = resolve_chrome_executable()
            self._chrome_path = chrome_path
        except ChromeExecutableNotFoundError as exc:
            self._init_error = str(exc)
            return None

        self._init_error = None
        self._client = AgentBrowserClient(
            session_name=self.session_name,
            policy_store=self.policy_store,
            db=self.db,
            binary_path=bin_path,
            chrome_executable=chrome_path,
            profile_dir=self.runtime_dir / "browser-profiles" / self.session_name,
            repo_root=self.repo_root,
        )
        return self._client

    @property
    def client(self) -> AgentBrowserClient:
        cli = self._try_init_client()
        if cli is None:
            raise BrowserServiceUnavailableError(
                self._init_error or "agent-browser or system Google Chrome is unavailable."
            )
        return cli

    @property
    def subagent(self) -> BrowserSubagent:
        if self._subagent is None:
            self._subagent = BrowserSubagent(
                llm_client=self.llm_client,
                browser_client=self.client,
                policy_store=self.policy_store,
                vision_inspector=self.vision_inspector,
                default_profile=self.default_profile,
                prompt_registry=self.prompt_registry,
                db=self.db,
            )
        return self._subagent

    @property
    def is_ready(self) -> bool:
        return self._try_init_client() is not None

    @property
    def is_browser_open(self) -> bool:
        return bool(self._client is not None and self._client._active)

    def get_session_allowed_domains(self, session_id: str | None) -> set[str]:
        if not session_id:
            return set()
        return set(self._session_allowed_domains.get(session_id, ()))

    def allow_domain_for_session(self, session_id: str | None, domain: str) -> None:
        if not session_id or not domain:
            return
        norm = normalize_domain(domain)
        self._session_allowed_domains.setdefault(session_id, set()).add(norm)

    def get_run(self, run_id: str) -> BrowserSubagentRunState | None:
        return self._runs.get(run_id)

    def clear_session_runs(self, session_id: str) -> int:
        """Remove tracked browser runs and session-scoped domain grants for a deleted session."""
        if not session_id:
            return 0
        self._session_allowed_domains.pop(session_id, None)
        removed_ids = [rid for rid, state in self._runs.items() if state.session_id == session_id]
        for rid in removed_ids:
            self._runs.pop(rid, None)
        if self._active_run_id in removed_ids:
            self._active_run_id = None
        return len(removed_ids)

    def get_status(self) -> dict[str, Any]:
        cfg = self.policy_store.get()
        cli = self._try_init_client()
        binary_available = self._binary_path is not None
        chrome_installed = self._chrome_path is not None
        if not binary_available:
            try:
                self._binary_path = resolve_agent_browser_binary(repo_root=self.repo_root)
                binary_available = True
            except AgentBrowserNotFoundError:
                binary_available = False
        if not chrome_installed:
            try:
                self._chrome_path = resolve_chrome_executable()
                chrome_installed = True
            except ChromeExecutableNotFoundError:
                chrome_installed = False

        active_run_summary: dict[str, Any] | None = None
        if self._active_run_id and self._active_run_id in self._runs:
            r = self._runs[self._active_run_id]
            active_run_summary = {
                "run_id": r.run_id,
                "session_id": r.session_id,
                "status": r.status,
                "steps_completed": r.steps_completed,
                "step_limit": r.step_limit,
                "current_url": r.current_url,
                "summary": r.last_summary,
            }

        history_count = len(self.db.list_domain_history(limit=500)) if self.db is not None else 0
        profile_path = (
            str(cli.profile_dir)
            if cli is not None
            else str(self.runtime_dir / "browser-profiles" / self.session_name)
        )
        return {
            "ready": cli is not None,
            "error": self._init_error if cli is None else None,
            "binary_available": binary_available,
            "binary_path": str(self._binary_path) if self._binary_path is not None else None,
            "chrome_installed": chrome_installed,
            "chrome_path": str(self._chrome_path) if self._chrome_path is not None else None,
            "profile_mode": cfg.profile_mode,
            "headless": cfg.headless,
            "idle_close_seconds": cfg.idle_close_seconds,
            "step_checkpoint": cfg.step_checkpoint,
            "max_identical_failures": cfg.max_identical_failures,
            "action_guardrails": cfg.action_guardrails.model_dump(mode="json"),
            "browser_open": self.is_browser_open,
            "session_name": cli.session_name if cli is not None else self.session_name,
            "profile_path": profile_path,
            "active_tabs": [],
            "active_run": active_run_summary,
            "policy_summary": {
                "allowlist_count": len(cfg.allowlist),
                "blocklist_count": len(cfg.blocklist),
                "history_count": history_count,
            },
        }

    def update_settings(
        self,
        *,
        headless: bool | None = None,
        profile_mode: ProfileMode | None = None,
        idle_close_seconds: int | None = None,
        step_checkpoint: int | None = None,
        max_identical_failures: int | None = None,
        action_guardrails: ActionGuardrails | Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        self.policy_store.update_settings(
            headless=headless,
            profile_mode=profile_mode,
            idle_close_seconds=idle_close_seconds,
            step_checkpoint=step_checkpoint,
            max_identical_failures=max_identical_failures,
            action_guardrails=action_guardrails,
        )
        return self.get_status()

    def get_policy(self) -> dict[str, Any]:
        cfg = self.policy_store.get()
        history = (
            [
                {
                    "domain": h.domain,
                    "first_visited_at": h.first_visited_at,
                    "last_visited_at": h.last_visited_at,
                    "visit_count": h.visit_count,
                    "last_url": h.last_url,
                    "last_mode": h.last_mode,
                    "last_decision": h.last_decision,
                }
                for h in self.db.list_domain_history(limit=200)
            ]
            if self.db is not None
            else []
        )
        return {
            "ok": True,
            "allowlist": list(cfg.allowlist),
            "blocklist": list(cfg.blocklist),
            "history": history,
            "action_guardrails": cfg.action_guardrails.model_dump(mode="json"),
        }

    def add_allowlist(self, domain: str) -> dict[str, Any]:
        self.policy_store.add_allowlist(domain)
        return self.get_policy()

    def remove_allowlist(self, domain: str) -> dict[str, Any]:
        self.policy_store.remove_allowlist(domain)
        return self.get_policy()

    def add_blocklist(self, domain: str) -> dict[str, Any]:
        self.policy_store.add_blocklist(domain)
        return self.get_policy()

    def remove_blocklist(self, domain: str) -> dict[str, Any]:
        self.policy_store.remove_blocklist(domain)
        return self.get_policy()

    def clear_history(self) -> int:
        if self.db is None:
            return 0
        return self.db.clear_domain_history()

    def delete_history_entry(self, domain: str) -> tuple[str, bool]:
        norm = normalize_domain(domain)
        if self.db is None:
            return norm, False
        return norm, self.db.delete_domain_history_entry(norm)

    async def close_browser(self) -> bool:
        if self._client is None:
            return True
        return await self._client.close()

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()

    async def run_doctor(self, *, run_live_check: bool = True) -> dict[str, Any]:
        cli = self._try_init_client()
        if cli is None:
            bin_path: str | None = None
            bin_ok = False
            bin_err: str | None = None
            try:
                resolved_bin = resolve_agent_browser_binary(repo_root=self.repo_root)
                bin_path = str(resolved_bin)
                bin_ok = True
            except AgentBrowserNotFoundError as exc:
                bin_err = str(exc)

            chrome_path: str | None = None
            chrome_ok = False
            chrome_err: str | None = None
            try:
                resolved_chrome = resolve_chrome_executable()
                chrome_path = str(resolved_chrome)
                chrome_ok = True
            except ChromeExecutableNotFoundError as exc:
                chrome_err = str(exc)

            return {
                "ok": False,
                "binary_check": {
                    "ok": bin_ok,
                    "path": bin_path,
                    "version": "",
                    "error": bin_err,
                },
                "chrome_check": {
                    "ok": chrome_ok,
                    "path": chrome_path,
                    "version": "",
                    "error": chrome_err,
                },
                "live_snapshot_check": {
                    "ok": not run_live_check,
                    "skipped": True,
                    "reason": "prerequisite binary_check or chrome_check failed",
                },
            }

        return await run_browser_doctor(cli, run_live_check=run_live_check)

    async def start_subagent_task(
        self,
        task: str,
        *,
        session_id: str | None = None,
        profile: ModelProfile | None = None,
        reasoning_effort: str | None = None,
        max_steps: int | None = None,
        on_step: StepCallback | None = None,
        extra_allowed_domains: Collection[str] | None = None,
    ) -> tuple[BrowserSubagentRunState, BrowserSubagentResult]:
        allowed = self.get_session_allowed_domains(session_id)
        if extra_allowed_domains:
            allowed.update(extra_allowed_domains)
        async with self._run_lock:
            state, res = await self.subagent.start_run(
                task,
                session_id=session_id,
                profile=profile,
                reasoning_effort=reasoning_effort,
                run_allowed_domains=sorted(allowed),
                max_steps=max_steps,
                on_step=on_step,
            )
            self._runs[state.run_id] = state
            self._active_run_id = state.run_id
            if session_id and state.run_allowed_domains:
                self._session_allowed_domains.setdefault(session_id, set()).update(
                    state.run_allowed_domains
                )
            return state, res

    async def resume_subagent_after_approval(
        self,
        run_id: str,
        *,
        decision: Literal[
            "allow_once",
            "always_allow",
            "block",
            "approved",
            "denied",
            "approve",
            "deny",
        ],
        on_step: StepCallback | None = None,
    ) -> BrowserSubagentResult:
        state = self._runs.get(run_id)
        if state is None:
            raise KeyError(f"Browser run not found: {run_id!r}")
        if decision == "allow_once" and state.pending_approval and state.pending_approval.domain:
            self.allow_domain_for_session(state.session_id, state.pending_approval.domain)
        async with self._run_lock:
            res = await self.subagent.resume_after_approval(
                state,
                decision=decision,
                on_step=on_step,
            )
            if state.session_id and state.run_allowed_domains:
                self._session_allowed_domains.setdefault(state.session_id, set()).update(
                    state.run_allowed_domains
                )
            return res

    async def continue_run(
        self,
        run_id: str,
        *,
        extra_steps: int | None = None,
        on_step: StepCallback | None = None,
    ) -> BrowserSubagentResult:
        state = self._runs.get(run_id)
        if state is None:
            raise KeyError(f"Browser run not found: {run_id!r}")
        async with self._run_lock:
            return await self.subagent.continue_from_checkpoint(
                state,
                extra_steps=extra_steps,
                on_step=on_step,
            )

    def takeover_run(self, run_id: str) -> BrowserSubagentResult:
        state = self._runs.get(run_id)
        if state is None:
            raise KeyError(f"Browser run not found: {run_id!r}")
        return self.subagent.request_takeover(state)

    async def execute_direct_tool(
        self,
        canonical_name: str,
        arguments: Mapping[str, Any],
        *,
        session_id: str | None = None,
        extra_allowed_domains: Collection[str] | None = None,
    ) -> str:
        """Execute a direct non-subagent browser.* tool via AgentBrowserClient."""
        cli = self.client
        run_domains = self.get_session_allowed_domains(session_id)
        if extra_allowed_domains:
            run_domains.update(extra_allowed_domains)

        if canonical_name == "browser.open":
            url = str(arguments.get("url") or "").strip()
            wait_until = str(arguments.get("wait_until") or "domcontentloaded")
            if wait_until not in {"domcontentloaded", "load"}:
                wait_until = "domcontentloaded"
            res = await cli.open(
                url,
                run_allowed_domains=run_domains,
                wait_until=wait_until,  # type: ignore[arg-type]
            )
            return json.dumps({"ok": True, **res})

        if canonical_name == "browser.snapshot":
            res = await cli.snapshot(
                interactive=bool(arguments.get("interactive", True)),
                compact=bool(arguments.get("compact", True)),
                delta=bool(arguments.get("delta", False)),
                selector=(
                    str(arguments["selector"])
                    if isinstance(arguments.get("selector"), str)
                    else None
                ),
                depth=(
                    int(arguments["depth"])
                    if isinstance(arguments.get("depth"), int)
                    and not isinstance(arguments.get("depth"), bool)
                    else None
                ),
            )
            return json.dumps({"ok": True, **res})

        if canonical_name == "browser.read":
            raw_url = arguments.get("url")
            res = await cli.read(
                str(raw_url).strip() if isinstance(raw_url, str) and raw_url.strip() else None,
                filter_text=(
                    str(arguments["filter_text"])
                    if isinstance(arguments.get("filter_text"), str)
                    else None
                ),
                outline=bool(arguments.get("outline", False)),
                run_allowed_domains=run_domains,
            )
            return json.dumps({"ok": True, **res})

        if canonical_name == "browser.inspect":
            kind = str(arguments.get("kind") or "url")
            res = await cli.inspect(
                kind,  # type: ignore[arg-type]
                clear=bool(arguments.get("clear", False)),
                filter_pattern=(
                    str(arguments["filter_pattern"])
                    if isinstance(arguments.get("filter_pattern"), str)
                    else None
                ),
            )
            return json.dumps({"ok": True, **res})

        if canonical_name == "browser.screenshot":
            shots_dir = cli.repo_root / "runtime" / "screenshots"
            shots_dir.mkdir(parents=True, exist_ok=True)
            shot_path = shots_dir / f"browser_{uuid.uuid4().hex[:10]}.png"
            annotate = bool(arguments.get("annotate", True))
            res = await cli.screenshot(
                shot_path,
                annotate=annotate,
                full_page=bool(arguments.get("full_page", False)),
                selector=(
                    str(arguments["selector"])
                    if isinstance(arguments.get("selector"), str)
                    else None
                ),
            )
            actual_path = str(res.get("path") or shot_path)
            return json.dumps({"ok": True, "path": actual_path, "annotated": annotate, **res})

        if canonical_name == "browser.close":
            closed = await cli.close(close_all=bool(arguments.get("close_all", False)))
            return json.dumps({"ok": True, "closed": closed})

        if canonical_name == "browser.act":
            action = str(arguments.get("action") or "").strip().lower()
            ref = str(arguments.get("ref") or "")
            if action == "click":
                res = await cli.click(ref, observe=True, run_allowed_domains=run_domains)
                return json.dumps({"ok": True, **res})
            if action == "fill":
                text = str(arguments.get("text") or "")
                submit = bool(arguments.get("submit") or arguments.get("press_enter"))
                if submit:
                    rows = await cli.batch(
                        [["fill", ref, "--", text], ["press", "--", "Enter"]],
                        bail=True,
                        observe=True,
                        run_allowed_domains=run_domains,
                    )
                    return json.dumps(
                        {"ok": True, "batched": ["fill", "press_enter"], "steps": rows}
                    )
                res = await cli.fill(ref, text, observe=True)
                return json.dumps({"ok": True, **res})
            if action == "type":
                res = await cli.type_text(ref, str(arguments.get("text") or ""), observe=True)
                return json.dumps({"ok": True, **res})
            if action == "press":
                res = await cli.press(str(arguments.get("key") or ""), observe=True)
                return json.dumps({"ok": True, **res})
            if action == "select":
                res = await cli.select(ref, arguments.get("value") or "", observe=True)
                return json.dumps({"ok": True, **res})
            if action == "hover":
                res = await cli.hover(ref, observe=True)
                return json.dumps({"ok": True, **res})
            if action == "scroll":
                direction = str(arguments.get("direction") or "down")
                if direction not in {"up", "down", "left", "right"}:
                    direction = "down"
                res = await cli.scroll(
                    direction,  # type: ignore[arg-type]
                    pixels=(
                        int(arguments["pixels"])
                        if isinstance(arguments.get("pixels"), int)
                        and not isinstance(arguments.get("pixels"), bool)
                        else None
                    ),
                    selector=(
                        str(arguments["selector"])
                        if isinstance(arguments.get("selector"), str)
                        else None
                    ),
                )
                return json.dumps({"ok": True, **res})
            if action == "wait":
                ms = arguments.get("wait_ms")
                url = arguments.get("url")
                res = await cli.wait(
                    selector=(
                        str(arguments["selector"])
                        if isinstance(arguments.get("selector"), str)
                        else None
                    ),
                    text=str(arguments["text"]) if isinstance(arguments.get("text"), str) else None,
                    url=str(url) if isinstance(url, str) else None,
                    ms=(
                        int(ms)
                        if isinstance(ms, int) and not isinstance(ms, bool)
                        else (
                            500
                            if not any((arguments.get("selector"), arguments.get("text"), url))
                            else None
                        )
                    ),
                )
                return json.dumps({"ok": True, **res})
            if action == "upload":
                files = arguments.get("files") or []
                res = await cli.upload(ref, files)
                return json.dumps({"ok": True, **res})
            if action == "pdf":
                res = await cli.pdf(str(arguments.get("path") or ""))
                return json.dumps({"ok": True, **res})
            if action == "tabs":
                tab_action = str(arguments.get("tab_action") or "list")
                res = await cli.tabs(
                    tab_action,  # type: ignore[arg-type]
                    target=(
                        str(arguments["target"])
                        if isinstance(arguments.get("target"), str)
                        else None
                    ),
                    url=str(arguments["url"]) if isinstance(arguments.get("url"), str) else None,
                    run_allowed_domains=run_domains,
                )
                return json.dumps({"ok": True, **res})
            raise ValueError(f"Unsupported browser.act action: {action!r}")

        raise KeyError(f"Unknown browser tool: {canonical_name!r}")


__all__ = ["BrowserDomainApprovalRequiredError", "BrowserService", "BrowserServiceUnavailableError"]
