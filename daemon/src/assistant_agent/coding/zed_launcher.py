"""Policy-checked launcher for the isolated local Zed IDE binary (./bin/zed)."""

from __future__ import annotations

import os
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

from assistant_agent.coding.policy_store import CodingPolicyStore, ZedWindowMode
from assistant_agent.coding.staging import CodingStagingManager
from assistant_agent.coding.zed_config import ZedConfigSync

SpawnFn = Callable[[list[str]], Any]

_MISSING_BINARIES_MESSAGE = (
    "Local Zed binaries not found at ./zed/bin/zed and ./zed/libexec/zed-editor. "
    "Use the inline Pending Changes diff viewer or copy compiled binaries from your Zed build."
)


def _is_within(candidate: Path, parent: Path) -> bool:
    try:
        candidate.relative_to(parent)
        return True
    except ValueError:
        return False


def _default_spawn(argv: list[str]) -> subprocess.Popen[bytes]:
    return subprocess.Popen(
        argv,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        close_fds=True,
    )


class ZedLauncher:
    """Validates paths, syncs enforced Zed settings, and launches isolated ./bin/zed."""

    def __init__(
        self,
        *,
        repo_root: Path | str,
        policy_store: CodingPolicyStore,
        staging: CodingStagingManager,
        template_path: Path | str | None = None,
        spawn_fn: SpawnFn | None = None,
    ) -> None:
        self.repo_root = Path(repo_root).resolve(strict=False)
        self.policy_store = policy_store
        self.staging = staging
        self.template_path = (
            Path(template_path)
            if template_path is not None
            else (self.repo_root / "config" / "zed" / "settings.json")
        )
        self._spawn = spawn_fn or _default_spawn

    @property
    def launcher_path(self) -> Path:
        return self.repo_root / "bin" / "zed"

    @property
    def zed_bin_path(self) -> Path:
        return self.repo_root / "zed" / "bin" / "zed"

    @property
    def zed_editor_path(self) -> Path:
        return self.repo_root / "zed" / "libexec" / "zed-editor"

    def binaries_available(self) -> bool:
        return (
            self.launcher_path.is_file()
            and os.access(self.launcher_path, os.X_OK)
            and self.zed_bin_path.is_file()
            and os.access(self.zed_bin_path, os.X_OK)
            and self.zed_editor_path.is_file()
            and os.access(self.zed_editor_path, os.X_OK)
        )

    def _validate_target_path(self, raw_path: str) -> Path:
        candidate = Path(raw_path).expanduser().resolve(strict=False)
        cfg = self.policy_store.get()

        # Always reject protected paths (even if nested inside an allowed directory).
        for prot in cfg.protected_directories:
            prot_resolved = Path(prot).expanduser().resolve(strict=False)
            if candidate == prot_resolved or _is_within(candidate, prot_resolved):
                raise PermissionError(f"Path is protected by coding policy: {candidate}")

        # Require target to fall within an allowed directory (unless empty allowlist? No, strict).
        allowed_roots = [
            Path(d).expanduser().resolve(strict=False) for d in cfg.allowed_directories
        ]
        if not any(candidate == root or _is_within(candidate, root) for root in allowed_roots):
            raise PermissionError(f"Path is outside allowed workspace directories: {candidate}")
        return candidate

    def _ensure_empty_baseline(self) -> Path:
        baseline = self.staging.staging_dir / "_empty_baseline"
        self.staging.staging_dir.mkdir(parents=True, exist_ok=True)
        if not baseline.exists():
            baseline.write_text("", encoding="utf-8")
            os.chmod(baseline, 0o600)
        return baseline

    def _sync_config(self) -> None:
        if self.template_path.is_file():
            ZedConfigSync(
                template_path=self.template_path,
                target_path=self.policy_store.zed_data_dir / "config" / "settings.json",
            ).sync()

    def open(
        self,
        *,
        path: str | None = None,
        line: int | None = None,
        col: int | None = None,
        diff_change_ids: list[str] | None = None,
        window_mode: ZedWindowMode | None = None,
    ) -> dict[str, Any]:
        """Validate target(s), sync Zed settings, and spawn detached ./bin/zed."""
        cfg = self.policy_store.get()
        effective_mode: ZedWindowMode = window_mode or cfg.zed_window_mode

        argv: list[str] = [str(self.launcher_path)]
        fallback_diffs: list[dict[str, Any]] = []

        if diff_change_ids:
            for cid in diff_change_ids:
                rec = self.staging.get_change(cid)
                if rec is None:
                    raise FileNotFoundError(f"Staged change not found: {cid}")
                after_path = self._validate_target_path(rec.path)
                if rec.existed_before and rec.backup_path:
                    before_path = Path(rec.backup_path).resolve(strict=False)
                else:
                    before_path = self._ensure_empty_baseline()
                argv.extend(["--diff", str(before_path), str(after_path)])
                fallback_diffs.append(
                    {
                        "change_id": rec.change_id,
                        "path": str(after_path),
                        "operation": rec.operation,
                        "unified_diff": rec.unified_diff,
                    }
                )
        elif path is not None and path.strip():
            target = self._validate_target_path(path.strip())
            if target.is_dir():
                if effective_mode == "replace":
                    argv.extend(["--reuse", str(target)])
                elif effective_mode == "new":
                    argv.extend(["--new", str(target)])
                else:
                    argv.append(str(target))
            else:
                if line is not None and line > 0:
                    target_spec = (
                        f"{target}:{line}:{col}"
                        if (col is not None and col > 0)
                        else f"{target}:{line}"
                    )
                else:
                    target_spec = str(target)
                argv.extend(["-e", target_spec])
        elif cfg.active_workspace:
            target = self._validate_target_path(cfg.active_workspace)
            if effective_mode == "replace":
                argv.extend(["--reuse", str(target)])
            elif effective_mode == "new":
                argv.extend(["--new", str(target)])
            else:
                argv.append(str(target))
        else:
            raise ValueError("Provide a path, diff_change_ids, or configure an active workspace.")

        # Always run Enforced-Key Merge before launch (or fallback check).
        self._sync_config()

        if not self.binaries_available():
            return {
                "ok": False,
                "launched": False,
                "zed_available": False,
                "argv": [],
                "message": _MISSING_BINARIES_MESSAGE,
                "fallback_diffs": fallback_diffs,
            }

        self._spawn(argv)
        return {
            "ok": True,
            "launched": True,
            "zed_available": True,
            "argv": argv,
            "message": None,
            "fallback_diffs": [],
        }
