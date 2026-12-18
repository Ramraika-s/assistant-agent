#!/usr/bin/env python3
"""Opt-in CLI runner for the 5-check real-Chrome Web-LLM live diagnostic suite."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import tempfile
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

import httpx

_REPO_ROOT = Path(__file__).resolve().parents[2]
_DAEMON_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_DAEMON_SRC) not in sys.path:
    sys.path.insert(0, str(_DAEMON_SRC))

from assistant_agent.web_llm.chrome_manager import ChromeManager  # noqa: E402
from assistant_agent.web_llm.diagnostics import run_web_llm_diagnostics  # noqa: E402
from assistant_agent.web_llm.driver import WebLlmDriver  # noqa: E402
from assistant_agent.web_llm.registry import WebLlmRegistry  # noqa: E402

DEFAULT_DAEMON_URL = "http://127.0.0.1:8787"
DEFAULT_DIAGNOSTICS_TIMEOUT_SECONDS = 300.0

_STATUS_LABELS: dict[str, str] = {
    "pass": "PASS",
    "failover_pass": "FAILOVER",
    "fail": "FAIL",
    "skipped": "SKIP",
}


def _resolve_token(runtime_dir: Path, explicit_token: str | None) -> str:
    if explicit_token and explicit_token.strip():
        return explicit_token.strip()
    env_tok = os.environ.get("ASSISTANT_DAEMON_TOKEN", "").strip()
    if env_tok:
        return env_tok
    token_path = runtime_dir / "daemon.token"
    if not token_path.is_file():
        raise RuntimeError(
            f"Daemon token not found at {token_path}. Start the daemon or pass --token."
        )
    token = token_path.read_text(encoding="utf-8").strip()
    if not token:
        raise RuntimeError(f"Daemon token file at {token_path} is empty.")
    return token


def run_via_daemon(
    *,
    daemon_url: str,
    runtime_dir: Path,
    token: str | None = None,
    include_relaunch: bool = True,
    close_browser_after: bool = True,
    timeout_seconds: float = DEFAULT_DIAGNOSTICS_TIMEOUT_SECONDS,
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    """Trigger POST /web-llm/diagnostics against the running daemon."""
    base_url = daemon_url.rstrip("/")
    resolved_token = _resolve_token(runtime_dir, token)
    with httpx.Client(
        base_url=base_url,
        timeout=httpx.Timeout(timeout_seconds, connect=5.0),
        transport=transport,
    ) as client:
        try:
            health_resp = client.get("/health", timeout=5.0)
        except httpx.HTTPError as exc:
            raise RuntimeError(
                f"Daemon not reachable at {base_url} ({exc}). "
                "Start assistant-agent-daemon or pass --standalone when the daemon is stopped."
            ) from exc
        if health_resp.status_code >= 400:
            raise RuntimeError(
                f"Daemon health check failed at {base_url}/health (HTTP {health_resp.status_code})."
            )

        resp = client.post(
            "/web-llm/diagnostics",
            headers={"Authorization": f"Bearer {resolved_token}"},
            json={
                "include_relaunch": include_relaunch,
                "close_browser_after": close_browser_after,
            },
        )
        if resp.status_code >= 400:
            detail = resp.text
            try:
                parsed = resp.json()
                if isinstance(parsed, dict) and parsed.get("detail"):
                    detail = str(parsed["detail"])
            except ValueError:
                pass
            raise RuntimeError(
                f"POST /web-llm/diagnostics failed (HTTP {resp.status_code}): {detail}"
            )
        payload = resp.json()
        if not isinstance(payload, dict):
            raise RuntimeError("Unexpected non-object JSON payload from /web-llm/diagnostics.")
        return payload


async def run_standalone(
    *,
    repo_root: Path,
    runtime_dir: Path,
    include_relaunch: bool = True,
    close_browser_after: bool = True,
    driver_factory: Callable[[WebLlmRegistry, ChromeManager, Path], WebLlmDriver] | None = None,
) -> dict[str, Any]:
    """Run diagnostics directly against WebLlmDriver using an isolated temp registry copy."""
    src_vault = runtime_dir / "credentials" / "web_llm.json"
    with tempfile.TemporaryDirectory(prefix="web-llm-smoke-") as tmp_dir_str:
        tmp_vault = Path(tmp_dir_str) / "web_llm.json"
        if src_vault.is_file():
            tmp_vault.write_text(src_vault.read_text(encoding="utf-8"), encoding="utf-8")
            os.chmod(tmp_vault, 0o600)

        registry = WebLlmRegistry(tmp_vault)
        chrome_manager = ChromeManager(
            repo_root=repo_root,
            runtime_dir=runtime_dir,
            registry=registry,
        )
        if driver_factory is not None:
            driver = driver_factory(registry, chrome_manager, runtime_dir)
        else:
            driver = WebLlmDriver(
                runtime_dir=runtime_dir,
                registry=registry,
                chrome_manager=chrome_manager,
            )
        try:
            return await run_web_llm_diagnostics(
                driver,
                include_relaunch=include_relaunch,
                close_browser_after=close_browser_after,
            )
        finally:
            await driver.aclose()


def _clip_cell(text: str, max_len: int) -> str:
    collapsed = " ".join((text or "").split())
    if len(collapsed) <= max_len:
        return collapsed
    return collapsed[: max_len - 1].rstrip() + "…"


def format_diagnostics_report(report: Mapping[str, Any]) -> str:
    """Render a crisp human-readable table for a Web-LLM diagnostics payload."""
    ok = bool(report.get("ok"))
    passed = int(report.get("passed", 0) or 0)
    failover = int(report.get("failover_passed", 0) or 0)
    failed = int(report.get("failed", 0) or 0)
    skipped = int(report.get("skipped", 0) or 0)
    duration_ms = int(report.get("duration_ms", 0) or 0)
    checks = list(report.get("checks") or [])
    total = len(checks)
    effective_passed = passed + failover

    overall = "PASS" if ok else "FAIL"
    lines: list[str] = [
        (
            f"Web-LLM Live Chrome Diagnostics: {overall} "
            f"({effective_passed}/{total} passed, {failover} failover, "
            f"{failed} failed, {skipped} skipped) in {duration_ms} ms"
        )
    ]
    if report.get("error"):
        lines.append(f"Error: {report['error']}")

    if not checks:
        return "\n".join(lines)

    header = f"{'CHECK':<24} {'STATUS':<10} {'SITE':<16} {'LATENCY':>9}  SNIPPET"
    lines.append("-" * len(header))
    lines.append(header)
    lines.append("-" * len(header))

    for chk in checks:
        if not isinstance(chk, Mapping):
            continue
        cid = str(chk.get("id") or chk.get("label") or "")
        raw_status = str(chk.get("status") or "fail")
        badge = _STATUS_LABELS.get(raw_status, raw_status.upper())
        target_site = str(chk.get("target_site") or "-")
        actual_site = chk.get("actual_site")
        if actual_site and str(actual_site) != target_site:
            site_col = f"{target_site}->{actual_site}"
        else:
            site_col = str(actual_site or target_site)
        latency_col = f"{int(chk.get('latency_ms', 0) or 0)} ms"
        snippet_text = str(chk.get("snippet") or "")
        if not snippet_text and chk.get("error"):
            snippet_text = str(chk["error"])
        lines.append(
            f"{cid:<24} {badge:<10} {site_col:<16} {latency_col:>9}  {_clip_cell(snippet_text, 84)}"
        )
        if chk.get("error") and chk.get("snippet"):
            lines.append(f"  error: {chk['error']}")
        failover_attempts = chk.get("failover_attempts") or []
        if failover_attempts:
            lines.append(f"  failover: {'; '.join(str(x) for x in failover_attempts)}")

    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run the 5-check real-Chrome Web-LLM live diagnostics suite.",
    )
    parser.add_argument(
        "--standalone",
        action="store_true",
        help=(
            "Run directly against WebLlmDriver using an isolated copy of web_llm.json "
            "(use only when assistant-agent-daemon is stopped)."
        ),
    )
    parser.add_argument(
        "--no-relaunch",
        action="store_true",
        help="Skip closing and relaunching Chrome inside check 5.",
    )
    parser.add_argument(
        "--keep-open",
        action="store_true",
        help="Keep the visible Chrome window open after diagnostics finish.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit the raw structured diagnostics JSON payload.",
    )
    parser.add_argument(
        "--url",
        default=os.environ.get("ASSISTANT_DAEMON_URL", DEFAULT_DAEMON_URL),
        help=f"Daemon base URL (default: {DEFAULT_DAEMON_URL}).",
    )
    parser.add_argument(
        "--token",
        default=None,
        help="Optional daemon bearer token (defaults to runtime/daemon.token).",
    )
    parser.add_argument(
        "--runtime-dir",
        type=Path,
        default=_REPO_ROOT / "runtime",
        help="Path to assistant-agent runtime directory (default: <repo>/runtime).",
    )
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    daemon_runner: Callable[..., dict[str, Any]] | None = None,
    standalone_runner: Callable[..., Any] | None = None,
) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    runtime_dir = args.runtime_dir.resolve(strict=False)
    include_relaunch = not bool(args.no_relaunch)
    close_browser_after = not bool(args.keep_open)

    try:
        if args.standalone:
            runner = standalone_runner or run_standalone
            report = asyncio.run(
                runner(
                    repo_root=_REPO_ROOT,
                    runtime_dir=runtime_dir,
                    include_relaunch=include_relaunch,
                    close_browser_after=close_browser_after,
                )
            )
        else:
            runner_sync = daemon_runner or run_via_daemon
            report = runner_sync(
                daemon_url=args.url,
                runtime_dir=runtime_dir,
                token=args.token,
                include_relaunch=include_relaunch,
                close_browser_after=close_browser_after,
            )
    except Exception as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc)}, indent=2))
        else:
            sys.stderr.write(f"ERROR: {exc}\n")
        return 1

    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(format_diagnostics_report(report))
    return 0 if bool(report.get("ok")) else 1


if __name__ == "__main__":
    raise SystemExit(main())
