"""Async operations service wrapping runtime maintenance, doctor, logs, and audit runner."""

from __future__ import annotations

import asyncio
import contextlib
import importlib.util
import os
import sqlite3
import subprocess
import sys
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from assistant_agent.memory.dlp import redact_secrets

SERVICE_UNIT_ALLOWLIST: dict[str, str] = {
    "llm": "assistant-agent-llm.service",
    "searxng": "assistant-agent-searxng.service",
    "daemon": "assistant-agent-daemon.service",
    "krunner": "assistant-agent-krunner.service",
    "tray": "assistant-agent-tray.service",
}

_MAX_AUDIT_OUTPUT_LINES = 500
_AUDIT_TIMEOUT_SECONDS = 600
_SCRIPT_MODULE_CACHE: dict[Path, Any] = {}


class AuditAlreadyRunningError(RuntimeError):
    """Raised when attempting to start a full-stack audit while one is already running."""


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _resolve_script_path(script_name: str, repo_root: Path) -> Path:
    candidate = (repo_root / "scripts" / script_name).resolve(strict=False)
    if candidate.is_file():
        return candidate
    fallback = (Path(__file__).resolve().parents[4] / "scripts" / script_name).resolve(strict=False)
    if fallback.is_file():
        return fallback
    raise FileNotFoundError(f"Script not found: {script_name} (checked {candidate} and {fallback})")


def _load_script_module(script_name: str, repo_root: Path) -> Any:
    script_path = _resolve_script_path(script_name, repo_root)
    cached = _SCRIPT_MODULE_CACHE.get(script_path)
    if cached is not None:
        return cached
    module_name = f"assistant_agent_ops_{script_path.stem}"
    spec = importlib.util.spec_from_file_location(module_name, script_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load script module from {script_path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    _SCRIPT_MODULE_CACHE[script_path] = module
    return module


@dataclass(slots=True)
class AuditJobState:
    """State of the current or most recent full-stack audit job."""

    status: Literal["idle", "running", "passed", "failed"] = "idle"
    job_id: str | None = None
    started_at: str | None = None
    finished_at: str | None = None
    duration_ms: int | None = None
    exit_code: int | None = None
    output_lines: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "job_id": self.job_id,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "duration_ms": self.duration_ms,
            "exit_code": self.exit_code,
            "output_lines": list(self.output_lines),
        }


class OpsService:
    """Non-blocking operations wrapper for maintenance, diagnostics, logs, and audit."""

    def __init__(
        self,
        *,
        repo_root: Path,
        runtime_dir: Path,
        db_path: Path,
        token_path: Path,
        api_token: str,
        doctor_runner: Callable[[Path], dict[str, Any]] | None = None,
        journalctl_runner: Callable[[list[str]], subprocess.CompletedProcess[str]] | None = None,
        audit_runner: Callable[[], Awaitable[tuple[int, list[str]]]] | None = None,
    ) -> None:
        self.repo_root = repo_root.resolve(strict=False)
        self.runtime_dir = runtime_dir.resolve(strict=False)
        self.db_path = db_path.resolve(strict=False)
        self.token_path = token_path.resolve(strict=False)
        self.api_token = api_token
        self._doctor_runner = doctor_runner
        self._journalctl_runner = journalctl_runner
        self._audit_runner = audit_runner

        self._audit_lock = asyncio.Lock()
        self._audit_state = AuditJobState()
        self._audit_task: asyncio.Task[None] | None = None
        self._audit_proc: asyncio.subprocess.Process | None = None

    def _collect_extra_secrets(self) -> list[str]:
        secrets: list[str] = []
        if self.api_token.strip():
            secrets.append(self.api_token.strip())
        if self.token_path.is_file():
            try:
                tok = self.token_path.read_text(encoding="utf-8").strip()
                if tok:
                    secrets.append(tok)
            except OSError:
                pass
        return secrets

    async def get_status(self) -> dict[str, Any]:
        mod = _load_script_module("maintain_runtime.py", self.repo_root)

        def _read() -> tuple[dict[str, Any], list[dict[str, Any]]]:
            status_payload = mod.cmd_status(self.runtime_dir)
            backups_list = mod.list_backups(self.runtime_dir)
            return status_payload, backups_list

        status_payload, backups_list = await asyncio.to_thread(_read)
        return {
            "ok": True,
            "runtime_dir": status_payload["runtime_dir"],
            "databases": status_payload["databases"],
            "directories": status_payload["directories"],
            "backups_summary": status_payload["backups"],
            "backups": backups_list,
            "daemon_token": status_payload["daemon_token"],
            "audit_running": self._audit_state.status == "running",
        }

    async def run_doctor(self) -> dict[str, Any]:
        if self._doctor_runner is not None:
            return await asyncio.to_thread(self._doctor_runner, self.runtime_dir)

        mod = _load_script_module("doctor.py", self.repo_root)

        def _execute() -> dict[str, Any]:
            checks = mod.run_all_checks(self.runtime_dir)
            overall = mod.compute_overall_status(checks)
            return {
                "overall_status": overall,
                "timestamp_utc": _utc_now_iso(),
                "runtime_dir": str(self.runtime_dir),
                "checks": checks,
            }

        return await asyncio.to_thread(_execute)

    async def list_backups(self) -> list[dict[str, Any]]:
        mod = _load_script_module("maintain_runtime.py", self.repo_root)
        return await asyncio.to_thread(mod.list_backups, self.runtime_dir)

    async def create_backup(self, *, keep: int = 7) -> dict[str, Any]:
        mod = _load_script_module("maintain_runtime.py", self.repo_root)
        return await asyncio.to_thread(mod.cmd_backup, self.runtime_dir, keep)

    async def verify_backup(self, backup_name: str) -> dict[str, Any]:
        mod = _load_script_module("maintain_runtime.py", self.repo_root)
        mod.validate_backup_name(backup_name)
        backups_dir = (self.runtime_dir / "backups").resolve(strict=False)
        raw_target = backups_dir / backup_name
        if raw_target.is_symlink():
            raise ValueError(f"Refusing to verify symlink backup target: {backup_name!r}")
        target = raw_target.resolve(strict=False)
        if target.parent != backups_dir:
            raise ValueError(f"Invalid backup target path for {backup_name!r}")
        if not target.is_dir():
            raise FileNotFoundError(f"Backup directory not found: {backup_name}")

        try:
            res = await asyncio.to_thread(mod.cmd_verify, self.runtime_dir, target)
        except (RuntimeError, sqlite3.Error, ValueError) as exc:
            return {
                "ok": False,
                "backup_name": backup_name,
                "backup_dir": str(target),
                "created_at_utc": None,
                "verified_databases": [],
                "error": str(exc),
            }
        return {
            "ok": True,
            "backup_name": backup_name,
            "backup_dir": res["backup_dir"],
            "created_at_utc": res.get("created_at_utc"),
            "verified_databases": res["verified_databases"],
            "error": None,
        }

    async def delete_backup(self, backup_name: str) -> dict[str, Any]:
        mod = _load_script_module("maintain_runtime.py", self.repo_root)
        return await asyncio.to_thread(mod.delete_backup, self.runtime_dir, backup_name)

    async def preview_cleanup(self, *, days: int = 7) -> dict[str, Any]:
        mod = _load_script_module("maintain_runtime.py", self.repo_root)
        return await asyncio.to_thread(mod.cmd_cleanup, self.runtime_dir, float(days), False)

    async def apply_cleanup(self, *, days: int = 7) -> dict[str, Any]:
        mod = _load_script_module("maintain_runtime.py", self.repo_root)
        return await asyncio.to_thread(mod.cmd_cleanup, self.runtime_dir, float(days), True)

    async def checkpoint_sqlite(self) -> dict[str, Any]:
        def _checkpoint() -> dict[str, Any]:
            wal_path = Path(f"{self.db_path}-wal")
            wal_bytes_before = wal_path.stat().st_size if wal_path.is_file() else 0
            conn = sqlite3.connect(str(self.db_path), timeout=30.0)
            try:
                conn.execute("PRAGMA busy_timeout=30000;")
                row = conn.execute("PRAGMA wal_checkpoint(TRUNCATE);").fetchone()
            finally:
                conn.close()
            busy = int(row[0]) if row is not None and len(row) >= 1 else 1
            log_frames = int(row[1]) if row is not None and len(row) >= 2 else 0
            checkpointed_frames = int(row[2]) if row is not None and len(row) >= 3 else 0
            wal_bytes_after = wal_path.stat().st_size if wal_path.is_file() else 0
            return {
                "ok": busy == 0,
                "busy": busy,
                "log_frames": log_frames,
                "checkpointed_frames": checkpointed_frames,
                "wal_bytes_before": wal_bytes_before,
                "wal_bytes_after": wal_bytes_after,
            }

        return await asyncio.to_thread(_checkpoint)

    async def get_service_logs(self, service: str, *, lines: int = 80) -> dict[str, Any]:
        if service not in SERVICE_UNIT_ALLOWLIST:
            allowed = ", ".join(sorted(SERVICE_UNIT_ALLOWLIST))
            raise ValueError(f"Unknown service {service!r}; allowed: {allowed}")
        unit = SERVICE_UNIT_ALLOWLIST[service]
        clamped = max(10, min(200, int(lines)))
        argv = [
            "journalctl",
            "--user",
            "-u",
            unit,
            "-n",
            str(clamped),
            "--no-pager",
            "-o",
            "short-iso",
        ]

        def _run() -> subprocess.CompletedProcess[str]:
            if self._journalctl_runner is not None:
                return self._journalctl_runner(argv)
            return subprocess.run(
                argv,
                text=True,
                capture_output=True,
                timeout=15,
                check=False,
            )

        proc = await asyncio.to_thread(_run)
        raw = proc.stdout
        if not raw.strip() and proc.returncode != 0 and proc.stderr.strip():
            raw = proc.stderr
        scrubbed = redact_secrets(raw, extra_secrets=self._collect_extra_secrets())
        return {
            "service": service,
            "unit": unit,
            "lines": clamped,
            "log_text": scrubbed,
        }

    async def start_audit(
        self,
        *,
        on_complete: Callable[[AuditJobState], None] | None = None,
    ) -> dict[str, Any]:
        async with self._audit_lock:
            if self._audit_state.status == "running":
                raise AuditAlreadyRunningError("A full-stack audit is already running")
            job_id = str(uuid.uuid4())
            self._audit_state = AuditJobState(
                status="running",
                job_id=job_id,
                started_at=_utc_now_iso(),
                finished_at=None,
                duration_ms=None,
                exit_code=None,
                output_lines=[],
            )
            self._audit_task = asyncio.create_task(
                self._run_audit_job(job_id, on_complete=on_complete)
            )
            return self._audit_state.to_dict()

    async def _run_audit_job(
        self,
        job_id: str,
        *,
        on_complete: Callable[[AuditJobState], None] | None = None,
    ) -> None:
        t0 = time.monotonic()
        secrets = self._collect_extra_secrets()
        output_lines: list[str] = []
        exit_code = 1

        try:
            if self._audit_runner is not None:
                exit_code, raw_lines = await self._audit_runner()
                for line in raw_lines:
                    cleaned = redact_secrets(str(line).rstrip("\r\n"), extra_secrets=secrets)
                    output_lines.append(cleaned)
                    if len(output_lines) > _MAX_AUDIT_OUTPUT_LINES:
                        output_lines = output_lines[-_MAX_AUDIT_OUTPUT_LINES:]
            else:
                script_path = _resolve_script_path("verify_full_stack_audit.py", self.repo_root)
                proc = await asyncio.create_subprocess_exec(
                    sys.executable,
                    str(script_path),
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.STDOUT,
                    cwd=str(self.repo_root),
                    env={**os.environ, "PYTHONUNBUFFERED": "1"},
                )
                self._audit_proc = proc

                async def _drain() -> int:
                    assert proc.stdout is not None
                    while True:
                        raw_line = await proc.stdout.readline()
                        if not raw_line:
                            break
                        decoded = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
                        cleaned = redact_secrets(decoded, extra_secrets=secrets)
                        output_lines.append(cleaned)
                        if len(output_lines) > _MAX_AUDIT_OUTPUT_LINES:
                            del output_lines[: len(output_lines) - _MAX_AUDIT_OUTPUT_LINES]
                        self._audit_state.output_lines = list(output_lines)
                    return await proc.wait()

                try:
                    exit_code = await asyncio.wait_for(_drain(), timeout=_AUDIT_TIMEOUT_SECONDS)
                except TimeoutError:
                    proc.kill()
                    await proc.wait()
                    output_lines.append(
                        f"ERROR: Full-stack audit timed out after {_AUDIT_TIMEOUT_SECONDS}s"
                    )
                    exit_code = 124
                finally:
                    self._audit_proc = None
        except asyncio.CancelledError:
            if self._audit_proc is not None and self._audit_proc.returncode is None:
                self._audit_proc.terminate()
                try:
                    await asyncio.wait_for(self._audit_proc.wait(), timeout=5.0)
                except TimeoutError:
                    self._audit_proc.kill()
                    await self._audit_proc.wait()
                self._audit_proc = None
            raise
        except Exception as exc:  # pragma: no cover - defensive fallback
            output_lines.append(redact_secrets(f"ERROR: {exc}", extra_secrets=secrets))
            exit_code = 1
        finally:
            self._audit_proc = None

        elapsed_ms = int((time.monotonic() - t0) * 1000)
        self._audit_state = AuditJobState(
            status="passed" if exit_code == 0 else "failed",
            job_id=job_id,
            started_at=self._audit_state.started_at,
            finished_at=_utc_now_iso(),
            duration_ms=elapsed_ms,
            exit_code=exit_code,
            output_lines=output_lines[-_MAX_AUDIT_OUTPUT_LINES:],
        )
        if on_complete is not None:
            on_complete(self._audit_state)

    def get_audit_status(self) -> dict[str, Any]:
        return self._audit_state.to_dict()

    async def aclose(self) -> None:
        if self._audit_proc is not None and self._audit_proc.returncode is None:
            self._audit_proc.terminate()
        if self._audit_task is not None and not self._audit_task.done():
            self._audit_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._audit_task
        self._audit_task = None
