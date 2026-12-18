"""Reusable live Chrome diagnostic suite for Web-LLM browser fallback."""

from __future__ import annotations

import asyncio
import logging
import re
import time
from datetime import UTC, datetime
from typing import Any, Literal
from weakref import WeakKeyDictionary

from .driver import WebLlmDriver, WebLlmQueryResult
from .registry import WEB_LLM_SITES, WebLlmSiteId

logger = logging.getLogger(__name__)

DiagnosticCheckStatus = Literal["pass", "failover_pass", "fail", "skipped"]

_SNIPPET_MAX_CHARS = 220
_DIAGNOSTIC_LOCKS: WeakKeyDictionary[Any, asyncio.Lock] = WeakKeyDictionary()
_FALLBACK_LOCK = asyncio.Lock()

_GEMINI_SAID_PREFIX_RE = re.compile(r"^\s*gemini\s+said\b", re.I)


class WebLlmDiagnosticsConflictError(RuntimeError):
    """Raised when a Web-LLM diagnostic run is requested while another is active."""


def _get_driver_lock(driver: Any) -> asyncio.Lock:
    try:
        lock = _DIAGNOSTIC_LOCKS.get(driver)
        if lock is None:
            lock = asyncio.Lock()
            _DIAGNOSTIC_LOCKS[driver] = lock
        return lock
    except TypeError:
        return _FALLBACK_LOCK


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _truncate_snippet(text: str, max_chars: int = _SNIPPET_MAX_CHARS) -> str:
    collapsed = " ".join((text or "").split())
    if len(collapsed) <= max_chars:
        return collapsed
    return collapsed[: max_chars - 1].rstrip() + "…"


def build_web_llm_status_dict(driver: WebLlmDriver) -> dict[str, Any]:
    """Build a WebLlmStatusResponse-compatible dictionary directly from driver state."""
    cfg = driver.registry.get_config()
    chrome_exe = driver.chrome_manager.resolve_chrome_executable()
    providers_map = {
        site: driver.registry.get_effective_site_status(site) for site in WEB_LLM_SITES
    }
    return {
        "enabled": cfg.enabled,
        "default_provider": cfg.default_provider,
        "idle_close_seconds": cfg.idle_close_seconds,
        "max_concurrent_tabs": cfg.max_concurrent_tabs,
        "redact_pii": cfg.redact_pii,
        "chrome_installed": chrome_exe is not None,
        "chrome_path": str(chrome_exe) if chrome_exe is not None else None,
        "chrome_initialized": cfg.chrome_initialized,
        "needs_chrome_init": cfg.needs_chrome_init,
        "downloaded_by_daemon": cfg.downloaded_by_daemon,
        "browser_open": driver.is_browser_open,
        "active_tabs": driver.active_tabs,
        "profile_path": str(driver.profile_dir),
        "providers": providers_map,
    }


def _make_check_entry(
    *,
    check_id: str,
    label: str,
    target_site: WebLlmSiteId,
    actual_site: str | None,
    status: DiagnosticCheckStatus,
    latency_ms: int,
    snippet: str,
    failover_attempts: list[str] | tuple[str, ...] = (),
    error: str | None = None,
) -> dict[str, Any]:
    return {
        "id": check_id,
        "label": label,
        "target_site": target_site,
        "actual_site": actual_site,
        "status": status,
        "latency_ms": max(0, int(latency_ms)),
        "snippet": snippet,
        "failover_attempts": list(failover_attempts),
        "error": error,
    }


def _validate_chatgpt_arithmetic(res: WebLlmQueryResult) -> str | None:
    if res.site != "chatgpt":
        return f"Expected response from chatgpt, got {res.site}."
    text = res.content or ""
    if "364" not in text:
        return "Response did not contain expected arithmetic result '364'."
    if "can make mistakes" in text.lower():
        return "Response leaked ChatGPT disclaimer ('can make mistakes')."
    return None


def _validate_chatgpt_latex(res: WebLlmQueryResult) -> str | None:
    if res.site != "chatgpt":
        return f"Expected response from chatgpt, got {res.site}."
    text = (res.content or "").strip()
    if len(text) < 20 or len(text.split()) < 4:
        return "Response prose was unexpectedly short or empty."
    if "can make mistakes" in text.lower():
        return "Response leaked ChatGPT disclaimer ('can make mistakes')."
    if "Q Q" in text or "K K" in text:
        return "Response contained doubled KaTeX rendering artifacts ('Q Q' / 'K K')."
    return None


def _validate_gemini_arithmetic(res: WebLlmQueryResult) -> str | None:
    text = (res.content or "").strip()
    if "364" not in text:
        return "Response did not contain expected arithmetic result '364'."
    if text.lower() == "gemini":
        return "Response was bare placeholder 'Gemini'."
    if _GEMINI_SAID_PREFIX_RE.match(text):
        return "Response leaked 'Gemini said' speaker prefix."
    return None


def _validate_gemini_latex(res: WebLlmQueryResult) -> str | None:
    text = (res.content or "").strip()
    if text.lower() == "gemini" or len(text) < 20 or len(text.split()) < 4:
        return "Response did not contain substantive prose."
    if "opens in a new window" in text.lower():
        return "Response leaked 'Opens in a new window' UI clutter."
    if _GEMINI_SAID_PREFIX_RE.match(text):
        return "Response leaked 'Gemini said' speaker prefix."
    return None


async def _run_single_site_check(
    driver: WebLlmDriver,
    *,
    check_id: str,
    label: str,
    target_site: WebLlmSiteId,
    prompt: str,
    validator: Any,
    allow_failover_pass: bool,
) -> dict[str, Any]:
    t0 = time.monotonic()
    try:
        res = await driver.query(prompt, preferred_site=target_site)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        return _make_check_entry(
            check_id=check_id,
            label=label,
            target_site=target_site,
            actual_site=None,
            status="fail",
            latency_ms=elapsed_ms,
            snippet="",
            failover_attempts=[],
            error=str(exc),
        )

    err = validator(res)
    used_failover = res.site != target_site or bool(res.failover_attempts)
    if err is not None:
        status: DiagnosticCheckStatus = "fail"
    elif allow_failover_pass and used_failover:
        status = "failover_pass"
    else:
        status = "pass"

    return _make_check_entry(
        check_id=check_id,
        label=label,
        target_site=target_site,
        actual_site=res.site,
        status=status,
        latency_ms=res.latency_ms,
        snippet=_truncate_snippet(res.content),
        failover_attempts=res.failover_attempts,
        error=err,
    )


async def _run_multiturn_and_relaunch_check(
    driver: WebLlmDriver,
    *,
    target_site: WebLlmSiteId,
    include_relaunch: bool,
) -> dict[str, Any]:
    check_id = "multiturn_and_relaunch"
    label = "Multi-Turn & Browser Relaunch"
    t0 = time.monotonic()
    follow_up_prompt = (
        "Recent conversation:\n"
        "User: What is 14 x 26 ?\n"
        "Assistant: 364\n\n"
        "Now add 36 to that result."
    )

    try:
        res1 = await driver.query(follow_up_prompt)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        return _make_check_entry(
            check_id=check_id,
            label=label,
            target_site=target_site,
            actual_site=None,
            status="fail",
            latency_ms=elapsed_ms,
            snippet="",
            failover_attempts=[],
            error=str(exc),
        )

    failovers = list(res1.failover_attempts)
    if "400" not in (res1.content or ""):
        return _make_check_entry(
            check_id=check_id,
            label=label,
            target_site=target_site,
            actual_site=res1.site,
            status="fail",
            latency_ms=res1.latency_ms,
            snippet=_truncate_snippet(res1.content),
            failover_attempts=failovers,
            error="Multi-turn follow-up response did not contain expected '400'.",
        )

    if not include_relaunch or driver.active_tabs != 0:
        note = (
            "relaunch skipped (disabled)"
            if not include_relaunch
            else "relaunch skipped (active tabs)"
        )
        snippet = _truncate_snippet(f"follow-up: {res1.content} [{note}]")
        status: DiagnosticCheckStatus = "failover_pass" if failovers else "pass"
        return _make_check_entry(
            check_id=check_id,
            label=label,
            target_site=target_site,
            actual_site=res1.site,
            status=status,
            latency_ms=res1.latency_ms,
            snippet=snippet,
            failover_attempts=failovers,
            error=None,
        )

    try:
        await driver.close_browser()
        if driver.is_browser_open:
            elapsed_ms = int((time.monotonic() - t0) * 1000)
            return _make_check_entry(
                check_id=check_id,
                label=label,
                target_site=target_site,
                actual_site=res1.site,
                status="fail",
                latency_ms=max(res1.latency_ms, elapsed_ms),
                snippet=_truncate_snippet(res1.content),
                failover_attempts=failovers,
                error="close_browser() returned while browser context was still open.",
            )
        res2 = await driver.query("What is 9 x 9 ?")
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        return _make_check_entry(
            check_id=check_id,
            label=label,
            target_site=target_site,
            actual_site=res1.site,
            status="fail",
            latency_ms=max(res1.latency_ms, elapsed_ms),
            snippet=_truncate_snippet(res1.content),
            failover_attempts=failovers,
            error=f"Browser relaunch query failed: {exc}",
        )

    failovers.extend(res2.failover_attempts)
    total_ms = res1.latency_ms + res2.latency_ms
    combined_snippet = _truncate_snippet(
        f"follow-up: {_truncate_snippet(res1.content, 95)} | "
        f"relaunch: {_truncate_snippet(res2.content, 95)}"
    )
    if "81" not in (res2.content or ""):
        return _make_check_entry(
            check_id=check_id,
            label=label,
            target_site=target_site,
            actual_site=res2.site,
            status="fail",
            latency_ms=total_ms,
            snippet=combined_snippet,
            failover_attempts=failovers,
            error="Relaunch query response did not contain expected '81'.",
        )

    status = "failover_pass" if failovers else "pass"
    return _make_check_entry(
        check_id=check_id,
        label=label,
        target_site=target_site,
        actual_site=res2.site,
        status=status,
        latency_ms=total_ms,
        snippet=combined_snippet,
        failover_attempts=failovers,
        error=None,
    )


async def run_web_llm_diagnostics(
    driver: WebLlmDriver,
    *,
    include_relaunch: bool = True,
    close_browser_after: bool = True,
) -> dict[str, Any]:
    """Execute the 5-check real-Chrome Web-LLM diagnostic suite sequentially."""
    lock = _get_driver_lock(driver)
    if lock.locked():
        raise WebLlmDiagnosticsConflictError("Web-LLM live diagnostics are already running.")

    async with lock:
        started_at = _utc_now_iso()
        t0 = time.monotonic()

        cfg = driver.registry.get_config()
        preflight_error: str | None = None
        if not cfg.enabled:
            preflight_error = (
                "Web-LLM Browser Fallback is disabled. Enable it in APIs -> Web-LLM first."
            )
        elif not driver.chrome_manager.is_chrome_installed():
            preflight_error = (
                "Google Chrome is not installed or detected. "
                "Install Chrome in APIs -> Web-LLM first."
            )
        elif not cfg.chrome_initialized or cfg.needs_chrome_init:
            preflight_error = (
                "Google Chrome first-run initialization is not complete. "
                "Complete Chrome setup in APIs -> Web-LLM first."
            )

        if preflight_error is not None:
            finished_at = _utc_now_iso()
            duration_ms = max(0, int((time.monotonic() - t0) * 1000))
            return {
                "ok": False,
                "error": preflight_error,
                "started_at": started_at,
                "finished_at": finished_at,
                "duration_ms": duration_ms,
                "passed": 0,
                "failover_passed": 0,
                "failed": 0,
                "skipped": 0,
                "checks": [],
                "status": build_web_llm_status_dict(driver),
            }

        checks: list[dict[str, Any]] = []
        try:
            checks.append(
                await _run_single_site_check(
                    driver,
                    check_id="chatgpt_arithmetic",
                    label="ChatGPT Arithmetic",
                    target_site="chatgpt",
                    prompt="What is 14 x 26 ?",
                    validator=_validate_chatgpt_arithmetic,
                    allow_failover_pass=False,
                )
            )
            checks.append(
                await _run_single_site_check(
                    driver,
                    check_id="chatgpt_latex",
                    label="ChatGPT LaTeX / KaTeX",
                    target_site="chatgpt",
                    prompt=(
                        "Explain KV caching in 2 short sentences using inline LaTeX "
                        "for $Q_t$ and $K_{1:t}$."
                    ),
                    validator=_validate_chatgpt_latex,
                    allow_failover_pass=False,
                )
            )
            checks.append(
                await _run_single_site_check(
                    driver,
                    check_id="gemini_arithmetic",
                    label="Gemini Arithmetic",
                    target_site="gemini",
                    prompt="What is 14 x 26 ?",
                    validator=_validate_gemini_arithmetic,
                    allow_failover_pass=True,
                )
            )
            checks.append(
                await _run_single_site_check(
                    driver,
                    check_id="gemini_latex",
                    label="Gemini LaTeX / KaTeX",
                    target_site="gemini",
                    prompt=(
                        "Explain KV caching in 2 short sentences using inline LaTeX "
                        "for $Q_t$ and $K_{1:t}$."
                    ),
                    validator=_validate_gemini_latex,
                    allow_failover_pass=True,
                )
            )
            checks.append(
                await _run_multiturn_and_relaunch_check(
                    driver,
                    target_site=cfg.default_provider,
                    include_relaunch=include_relaunch,
                )
            )
        finally:
            if close_browser_after and driver.active_tabs == 0:
                try:
                    await driver.close_browser()
                except Exception as exc:
                    logger.warning("web_llm diagnostics failed to close browser cleanly: %s", exc)

        finished_at = _utc_now_iso()
        duration_ms = max(0, int((time.monotonic() - t0) * 1000))
        passed = sum(1 for c in checks if c["status"] == "pass")
        failover_passed = sum(1 for c in checks if c["status"] == "failover_pass")
        failed = sum(1 for c in checks if c["status"] == "fail")
        skipped = sum(1 for c in checks if c["status"] == "skipped")

        return {
            "ok": failed == 0,
            "error": None,
            "started_at": started_at,
            "finished_at": finished_at,
            "duration_ms": duration_ms,
            "passed": passed,
            "failover_passed": failover_passed,
            "failed": failed,
            "skipped": skipped,
            "checks": checks,
            "status": build_web_llm_status_dict(driver),
        }
