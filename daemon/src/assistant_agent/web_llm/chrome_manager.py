"""System Google Chrome discovery and rootless Fedora RPM userspace installation."""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import tempfile
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path

import httpx

from .registry import WebLlmRegistry

GOOGLE_CHROME_RPM_URL = "https://dl.google.com/linux/direct/google-chrome-stable_current_x86_64.rpm"
DEFAULT_SYSTEM_CHROME_PATHS: tuple[Path, ...] = (
    Path("/usr/bin/google-chrome-stable"),
    Path("/usr/bin/google-chrome"),
)
DEFAULT_SYSTEM_CHROME_NAMES: tuple[str, ...] = ("google-chrome-stable", "google-chrome")


class ChromeInstallError(RuntimeError):
    """Raised when downloading or extracting userspace Google Chrome fails."""


async def _default_rpm_extractor(rpm_path: Path, extract_dir: Path) -> None:
    """Extract an RPM archive in userspace using rpm2cpio + cpio (zero sudo)."""

    def _run_sync() -> None:
        rpm2cpio_bin = shutil.which("rpm2cpio")
        cpio_bin = shutil.which("cpio")
        if not rpm2cpio_bin:
            raise ChromeInstallError("rpm2cpio is not installed on the host.")
        if not cpio_bin:
            raise ChromeInstallError("cpio is not installed on the host.")

        with subprocess.Popen(
            [rpm2cpio_bin, str(rpm_path)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        ) as p_rpm:
            assert p_rpm.stdout is not None
            p_cpio = subprocess.run(
                [cpio_bin, "-idmv", "--quiet"],
                stdin=p_rpm.stdout,
                capture_output=True,
                cwd=str(extract_dir),
                check=False,
            )
            p_rpm.stdout.close()
            rpm_stderr = (
                p_rpm.stderr.read().decode("utf-8", errors="replace") if p_rpm.stderr else ""
            )
            rpm_rc = p_rpm.wait()

        if rpm_rc != 0:
            raise ChromeInstallError(
                f"rpm2cpio failed (exit {rpm_rc}): {rpm_stderr.strip() or 'unknown error'}"
            )
        if p_cpio.returncode != 0:
            cpio_err = p_cpio.stderr.decode("utf-8", errors="replace").strip()
            raise ChromeInstallError(
                f"cpio extraction failed (exit {p_cpio.returncode}): {cpio_err or 'unknown error'}"
            )

    await asyncio.to_thread(_run_sync)


class ChromeManager:
    """Discovers branded Google Chrome (never bundled Chromium) and installs userspace RPM."""

    def __init__(
        self,
        *,
        repo_root: Path,
        runtime_dir: Path | None = None,
        registry: WebLlmRegistry,
        transport: httpx.AsyncBaseTransport | None = None,
        system_chrome_paths: Sequence[Path] | None = None,
        which_fn: Callable[[str], str | None] | None = None,
        rpm_extractor: Callable[[Path, Path], Awaitable[None]] | None = None,
    ) -> None:
        self.repo_root = repo_root.resolve(strict=False)
        self.runtime_dir = (
            runtime_dir.resolve(strict=False)
            if runtime_dir is not None
            else (self.repo_root / "runtime").resolve(strict=False)
        )
        self.registry = registry
        self._transport = transport
        self._system_chrome_paths = (
            tuple(system_chrome_paths)
            if system_chrome_paths is not None
            else DEFAULT_SYSTEM_CHROME_PATHS
        )
        self._which_fn = which_fn or shutil.which
        self._rpm_extractor = rpm_extractor or _default_rpm_extractor
        self._install_lock = asyncio.Lock()

    @property
    def userspace_chrome_dir(self) -> Path:
        """Return directory holding daemon-extracted userspace Chrome."""
        return (self.runtime_dir / "browsers" / "chrome").resolve(strict=False)

    @property
    def userspace_chrome_executable(self) -> Path:
        """Return expected executable path for daemon-extracted Google Chrome."""
        return self.userspace_chrome_dir / "opt" / "google" / "chrome" / "google-chrome"

    @staticmethod
    def _is_executable_file(path: Path) -> bool:
        try:
            return path.is_file() and os.access(path, os.X_OK)
        except OSError:
            return False

    def resolve_chrome_executable(self) -> Path | None:
        """Resolve branded Google Chrome (system first, then userspace); never bundled Chromium."""
        for candidate in self._system_chrome_paths:
            if self._is_executable_file(candidate):
                return candidate

        for name in DEFAULT_SYSTEM_CHROME_NAMES:
            found = self._which_fn(name)
            if found:
                cand = Path(found)
                if self._is_executable_file(cand):
                    return cand

        if self._is_executable_file(self.userspace_chrome_executable):
            return self.userspace_chrome_executable

        return None

    def is_chrome_installed(self) -> bool:
        """Return True if a branded Google Chrome executable is available."""
        return self.resolve_chrome_executable() is not None

    async def install_chrome(self) -> Path:
        """Download Fedora x86_64 Chrome RPM and extract in userspace (zero sudo)."""
        async with self._install_lock:
            extract_dir = self.userspace_chrome_dir
            extract_dir.mkdir(parents=True, exist_ok=True)
            os.chmod(extract_dir, 0o700)

            fd, tmp_rpm_str = tempfile.mkstemp(
                prefix="google-chrome-",
                suffix=".rpm",
                dir=str(extract_dir),
            )
            os.close(fd)
            tmp_rpm = Path(tmp_rpm_str)

            try:
                async with (
                    httpx.AsyncClient(
                        follow_redirects=True,
                        timeout=180.0,
                        transport=self._transport,
                    ) as client,
                    client.stream("GET", GOOGLE_CHROME_RPM_URL) as resp,
                ):
                    resp.raise_for_status()
                    with tmp_rpm.open("wb") as out_f:
                        async for chunk in resp.aiter_bytes():
                            if chunk:
                                out_f.write(chunk)

                await self._rpm_extractor(tmp_rpm, extract_dir)

                exe = self.userspace_chrome_executable
                if not exe.is_file():
                    raise ChromeInstallError(
                        f"Extracted RPM did not produce expected binary at {exe}"
                    )
                if not os.access(exe, os.X_OK):
                    os.chmod(exe, 0o755)
                if not self._is_executable_file(exe):
                    raise ChromeInstallError(f"Extracted Chrome binary is not executable: {exe}")

                self.registry.set_downloaded_by_daemon(True, needs_chrome_init=True)
                return exe
            except ChromeInstallError:
                raise
            except httpx.HTTPError as exc:
                raise ChromeInstallError(f"Failed to download Google Chrome RPM: {exc}") from exc
            except OSError as exc:
                raise ChromeInstallError(f"Filesystem error during Chrome install: {exc}") from exc
            finally:
                tmp_rpm.unlink(missing_ok=True)
