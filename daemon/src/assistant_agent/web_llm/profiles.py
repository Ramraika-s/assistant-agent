"""Browser profile inspection, cache clearing, and full reset for web_llm and browser_mcp."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from .driver import WebLlmDriver
from .registry import WebLlmRegistry

BrowserProfileId = Literal["web_llm", "browser_mcp"]

CHROME_CACHE_SUBDIRS: tuple[Path, ...] = (
    Path("Default") / "Cache",
    Path("Default") / "Code Cache",
    Path("Default") / "GPUCache",
    Path("Default") / "Service Worker" / "CacheStorage",
    Path("ShaderCache"),
    Path("GrShaderCache"),
    Path("GraphiteDawnCache"),
    Path("DawnGraphiteCache"),
    Path("DawnWebGPUCache"),
)


def resolve_browser_mcp_profile_dir(
    *,
    repo_root: Path,
    runtime_dir: Path,
    explicit_dir: Path | None = None,
) -> Path:
    """Resolve the persistent userDataDir configured for the browser MCP server."""
    if explicit_dir is not None:
        return explicit_dir.resolve(strict=False)

    resolved_root = repo_root.resolve(strict=False)
    resolved_runtime = runtime_dir.resolve(strict=False)
    default_runtime = (resolved_root / "runtime").resolve(strict=False)

    # Read mcp_servers/browser/playwright-mcp.config.json when running against the real repo runtime
    if resolved_runtime == default_runtime:
        cfg_file = resolved_root / "mcp_servers" / "browser" / "playwright-mcp.config.json"
        if cfg_file.is_file():
            try:
                parsed = json.loads(cfg_file.read_text(encoding="utf-8"))
                raw_dir = (
                    ((parsed.get("browser") or {}).get("userDataDir"))
                    if isinstance(parsed, dict)
                    else None
                )
                if isinstance(raw_dir, str) and raw_dir.strip():
                    cand = Path(raw_dir.strip())
                    resolved_cand = (
                        cand if cand.is_absolute() else (cfg_file.parent / cand)
                    ).resolve(strict=False)
                    if resolved_cand.is_relative_to(resolved_root):
                        return resolved_cand
            except (OSError, ValueError):
                pass

    return (resolved_runtime / "browser-profile").resolve(strict=False)


def compute_dir_size_bytes(path: Path) -> int:
    """Recursively compute total byte size of regular files under path (ignoring symlinks)."""
    if not path.exists() or path.is_symlink() or not path.is_dir():
        return 0
    total = 0
    stack = [path]
    while stack:
        cur = stack.pop()
        try:
            with os.scandir(cur) as entries:
                for entry in entries:
                    try:
                        if entry.is_symlink():
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(Path(entry.path))
                        elif entry.is_file(follow_symlinks=False):
                            total += entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue
        except OSError:
            continue
    return total


def compute_cache_size_bytes(profile_dir: Path) -> int:
    """Compute combined byte size of Chrome cache subdirectories under profile_dir."""
    if not profile_dir.exists() or not profile_dir.is_dir():
        return 0
    total = 0
    for rel in CHROME_CACHE_SUBDIRS:
        sub = profile_dir / rel
        if sub.exists() and sub.is_dir() and not sub.is_symlink():
            total += compute_dir_size_bytes(sub)
    return total


@dataclass(frozen=True, slots=True)
class BrowserProfileInfo:
    """Disk and lifecycle summary for a managed persistent browser profile."""

    id: BrowserProfileId
    label: str
    path: str
    exists: bool
    total_bytes: int
    cache_bytes: int
    is_active: bool

    def to_dict(self) -> dict[str, Any]:
        """Serialize profile info for REST responses."""
        return {
            "id": self.id,
            "label": self.label,
            "path": self.path,
            "exists": self.exists,
            "total_bytes": self.total_bytes,
            "cache_bytes": self.cache_bytes,
            "is_active": self.is_active,
        }


class BrowserProfileManager:
    """Inspects, clears caches on, and resets the web_llm and browser_mcp browser profiles."""

    def __init__(
        self,
        *,
        repo_root: Path,
        runtime_dir: Path,
        registry: WebLlmRegistry,
        driver: WebLlmDriver,
        mcp_hub: Any = None,
        browser_mcp_profile_dir: Path | None = None,
        close_wait_seconds: float = 0.25,
        browser_mcp_close_fn: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        self.repo_root = repo_root.resolve(strict=False)
        self.runtime_dir = runtime_dir.resolve(strict=False)
        self.registry = registry
        self.driver = driver
        self.mcp_hub = mcp_hub
        self.web_llm_profile_dir = driver.profile_dir
        self.browser_mcp_profile_dir = resolve_browser_mcp_profile_dir(
            repo_root=self.repo_root,
            runtime_dir=self.runtime_dir,
            explicit_dir=browser_mcp_profile_dir,
        )
        self._close_wait_seconds = max(0.0, float(close_wait_seconds))
        self._browser_mcp_close_fn = browser_mcp_close_fn
        self._op_lock = asyncio.Lock()

    def _target_for(self, profile_id: str) -> tuple[BrowserProfileId, str, Path]:
        clean = profile_id.strip().lower()
        if clean == "web_llm":
            return "web_llm", "Web-LLM Chrome Profile", self.web_llm_profile_dir
        if clean == "browser_mcp":
            return "browser_mcp", "Browser MCP Profile", self.browser_mcp_profile_dir
        raise KeyError(f"Unknown browser profile: {profile_id!r}")

    def _is_browser_mcp_active(self) -> bool:
        pdir = self.browser_mcp_profile_dir
        for lock_name in ("SingletonLock", "SingletonSocket", "SingletonCookie", "lockfile"):
            cand = pdir / lock_name
            if cand.exists() or cand.is_symlink():
                return True
        return False

    def _is_active(self, profile_id: BrowserProfileId) -> bool:
        if profile_id == "web_llm":
            return self.driver.is_browser_open
        return self._is_browser_mcp_active()

    def list_profiles(self) -> list[BrowserProfileInfo]:
        """Return disk usage and active status for both web_llm and browser_mcp profiles."""
        items: list[BrowserProfileInfo] = []
        for pid in ("web_llm", "browser_mcp"):
            prof_id, label, pdir = self._target_for(pid)
            exists = pdir.exists() and pdir.is_dir()
            items.append(
                BrowserProfileInfo(
                    id=prof_id,
                    label=label,
                    path=str(pdir),
                    exists=exists,
                    total_bytes=compute_dir_size_bytes(pdir) if exists else 0,
                    cache_bytes=compute_cache_size_bytes(pdir) if exists else 0,
                    is_active=self._is_active(prof_id),
                )
            )
        return items

    async def _close_active_context(self, profile_id: BrowserProfileId) -> None:
        if profile_id == "web_llm":
            await self.driver.aclose()
            return

        if self._browser_mcp_close_fn is not None:
            with contextlib.suppress(Exception):
                await self._browser_mcp_close_fn()
            if self._close_wait_seconds > 0:
                await asyncio.sleep(self._close_wait_seconds)
            return

        if self.mcp_hub is not None:
            connected_fn = getattr(self.mcp_hub, "list_connected_servers", None)
            connected = connected_fn() if callable(connected_fn) else {}
            if isinstance(connected, dict) and "browser" in connected:
                call_fn = getattr(self.mcp_hub, "call_tool", None)
                if callable(call_fn):
                    with contextlib.suppress(Exception):
                        await call_fn("browser.browser_close", {})
                    if self._close_wait_seconds > 0:
                        await asyncio.sleep(self._close_wait_seconds)

    async def clear_cache(self, profile_id: str) -> dict[str, Any]:
        """Close active context and delete only cache subdirectories (preserving cookies/logins)."""
        prof_id, _, pdir = self._target_for(profile_id)
        async with self._op_lock:
            await self._close_active_context(prof_id)
            cleared_bytes = 0
            if pdir.exists() and pdir.is_dir():
                for rel in CHROME_CACHE_SUBDIRS:
                    sub = (pdir / rel).resolve(strict=False)
                    if not sub.is_relative_to(pdir.resolve(strict=False)):
                        continue
                    if sub.exists() and sub.is_dir() and not sub.is_symlink():
                        cleared_bytes += compute_dir_size_bytes(sub)
                        shutil.rmtree(sub)
            remaining_bytes = compute_dir_size_bytes(pdir) if pdir.exists() else 0
            return {
                "ok": True,
                "profile_id": prof_id,
                "cleared_bytes": cleared_bytes,
                "remaining_bytes": remaining_bytes,
            }

    async def reset_data(self, profile_id: str) -> dict[str, Any]:
        """Close active context, wipe the profile directory, and recreate it cleanly."""
        prof_id, _, pdir = self._target_for(profile_id)
        async with self._op_lock:
            await self._close_active_context(prof_id)
            cleared_bytes = compute_dir_size_bytes(pdir) if pdir.exists() else 0
            if pdir.exists():
                shutil.rmtree(pdir)
            pdir.mkdir(parents=True, exist_ok=True)
            os.chmod(pdir, 0o700)
            if prof_id == "web_llm":
                self.registry.reset_chrome_init()
            return {
                "ok": True,
                "profile_id": prof_id,
                "cleared_bytes": cleared_bytes,
            }
