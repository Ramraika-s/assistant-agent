"""Hermetic tests for Task 16B.1: scripts/install_ide.py & runtime maintenance guards."""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import os
import stat
import subprocess
import tarfile
import time
import zipfile
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

import pytest

_INSTALL_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "install_ide.py"
_MAINTAIN_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "maintain_runtime.py"


def _load_module(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    import sys

    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _make_paths(tmp_path: Path, mod: Any) -> Any:
    repo = tmp_path / "repo"
    repo.mkdir(parents=True, exist_ok=True)
    xdg = tmp_path / "xdg_data"
    return mod.IdePaths.from_repo_root(repo, xdg_data_home=xdg)


def _build_fake_tarball(
    *,
    wrapper: str | None = None,
    codium_content: bytes = b"#!/bin/sh\necho new-codium\n",
    include_portable_data: bool = False,
    extra_member: tuple[tarfile.TarInfo, bytes | None] | None = None,
) -> bytes:
    buf = io.BytesIO()
    prefix = f"{wrapper}/" if wrapper else ""
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        codium_info = tarfile.TarInfo(name=f"{prefix}bin/codium")
        codium_info.size = len(codium_content)
        codium_info.mode = 0o755
        tf.addfile(codium_info, io.BytesIO(codium_content))

        if include_portable_data:
            data_dir = tarfile.TarInfo(name=f"{prefix}data")
            data_dir.type = tarfile.DIRTYPE
            data_dir.mode = 0o700
            tf.addfile(data_dir)

        if extra_member is not None:
            info, payload = extra_member
            if payload is not None:
                info.size = len(payload)
                tf.addfile(info, io.BytesIO(payload))
            else:
                tf.addfile(info)

    return buf.getvalue()


class _FakeResponse:
    def __init__(self, body: bytes) -> None:
        self._stream = io.BytesIO(body)

    def read(self, size: int = -1) -> bytes:
        return self._stream.read(size)

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, *_args: object) -> None:
        self._stream.close()


def _make_fake_urlopen(routes: dict[str, bytes]) -> Any:
    def _fake(request: Any, *, timeout: float = 60.0) -> _FakeResponse:
        del timeout
        url = request.full_url if hasattr(request, "full_url") else str(request)
        if url not in routes:
            raise AssertionError(f"Unexpected URL requested: {url}")
        return _FakeResponse(routes[url])

    return _fake


def _create_fake_extension(ext_dir: Path) -> None:
    (ext_dir / "media").mkdir(parents=True, exist_ok=True)
    (ext_dir / "dist" / "webview").mkdir(parents=True, exist_ok=True)
    (ext_dir / "node_modules" / "left-pad").mkdir(parents=True, exist_ok=True)

    pkg = {
        "name": "assistant-ide-agent",
        "publisher": "assistant-local",
        "version": "0.1.0",
        "displayName": "Assistant Agent",
        "description": "Local-first AI Agent panel.",
        "engines": {"vscode": "^1.95.0"},
        "categories": ["AI", "Chat"],
        "main": "./dist/extension.js",
    }
    (ext_dir / "package.json").write_text(json.dumps(pkg, indent=2), encoding="utf-8")
    (ext_dir / "media" / "icon.svg").write_text("<svg></svg>\n", encoding="utf-8")
    (ext_dir / "dist" / "extension.js").write_text("module.exports = {};\n", encoding="utf-8")
    (ext_dir / "dist" / "webview" / "index.html").write_text(
        "<!doctype html><html></html>\n", encoding="utf-8"
    )
    (ext_dir / "node_modules" / "left-pad" / "index.js").write_text(
        "should not be bundled\n", encoding="utf-8"
    )


def test_sha256_verify_success_and_mismatch_preserves_existing_vscode(tmp_path: Path) -> None:
    mod = _load_module("install_ide_sha", _INSTALL_SCRIPT)
    paths = _make_paths(tmp_path, mod)

    # Seed existing ./vscode installation
    paths.codium_bin.parent.mkdir(parents=True, exist_ok=True)
    paths.codium_bin.write_text("#!/bin/sh\necho old-codium\n", encoding="utf-8")

    tarball_name = "VSCodium-linux-x64-1.99.0.tar.gz"
    tarball_bytes = _build_fake_tarball(codium_content=b"#!/bin/sh\necho new-codium\n")
    good_sha = hashlib.sha256(tarball_bytes).hexdigest()
    bad_sha = "0" * 64

    release_json = json.dumps(
        {
            "tag_name": "1.99.0",
            "assets": [
                {
                    "name": tarball_name,
                    "browser_download_url": f"https://example.invalid/{tarball_name}",
                },
                {
                    "name": f"{tarball_name}.sha256",
                    "browser_download_url": f"https://example.invalid/{tarball_name}.sha256",
                },
                {
                    "name": f"{tarball_name}.sha1",
                    "browser_download_url": f"https://example.invalid/{tarball_name}.sha1",
                },
            ],
        }
    ).encode("utf-8")

    # 1) Mismatch aborts and leaves existing ./vscode untouched.
    bad_routes = {
        mod.VSCODIUM_RELEASES_API: release_json,
        f"https://example.invalid/{tarball_name}.sha256": f"{bad_sha}  {tarball_name}\n".encode(),
        f"https://example.invalid/{tarball_name}": tarball_bytes,
    }
    with pytest.raises(RuntimeError, match="SHA-256 mismatch"):
        mod.install_or_update_ide(paths, urlopen_fn=_make_fake_urlopen(bad_routes))

    assert "old-codium" in paths.codium_bin.read_text(encoding="utf-8")
    assert not [p for p in paths.repo_root.iterdir() if p.name.startswith(".vscodium-stage.")]

    # 2) Matching SHA-256 atomically swaps in new VSCodium.
    good_routes = {
        mod.VSCODIUM_TAG_API_TEMPLATE.format(tag="1.99.0"): release_json,
        f"https://example.invalid/{tarball_name}.sha256": f"{good_sha}  {tarball_name}\n".encode(),
        f"https://example.invalid/{tarball_name}": tarball_bytes,
    }
    info = mod.install_or_update_ide(
        paths,
        version="1.99.0",
        urlopen_fn=_make_fake_urlopen(good_routes),
    )
    assert info.tag_name == "1.99.0"
    assert "new-codium" in paths.codium_bin.read_text(encoding="utf-8")
    assert not (paths.vscode_dir / "data").exists()


def test_portable_data_trap_rejected_and_staging_cleaned(tmp_path: Path) -> None:
    mod = _load_module("install_ide_portable", _INSTALL_SCRIPT)
    paths = _make_paths(tmp_path, mod)

    paths.codium_bin.parent.mkdir(parents=True, exist_ok=True)
    paths.codium_bin.write_text("#!/bin/sh\necho old\n", encoding="utf-8")

    tarball_name = "VSCodium-linux-x64-1.99.1.tar.gz"
    tarball_bytes = _build_fake_tarball(include_portable_data=True, wrapper="VSCodium-linux-x64")
    sha_hex = hashlib.sha256(tarball_bytes).hexdigest()
    release_json = json.dumps(
        {
            "tag_name": "1.99.1",
            "assets": [
                {
                    "name": tarball_name,
                    "browser_download_url": f"https://example.invalid/{tarball_name}",
                },
                {
                    "name": f"{tarball_name}.sha256",
                    "browser_download_url": f"https://example.invalid/{tarball_name}.sha256",
                },
            ],
        }
    ).encode("utf-8")

    routes = {
        mod.VSCODIUM_RELEASES_API: release_json,
        f"https://example.invalid/{tarball_name}.sha256": f"{sha_hex}  {tarball_name}\n".encode(),
        f"https://example.invalid/{tarball_name}": tarball_bytes,
    }
    with pytest.raises(RuntimeError, match="Portable-mode trap"):
        mod.install_or_update_ide(paths, urlopen_fn=_make_fake_urlopen(routes))

    assert "old" in paths.codium_bin.read_text(encoding="utf-8")
    assert not [p for p in paths.repo_root.iterdir() if p.name.startswith(".vscodium-stage.")]

    # Direct atomic_swap_directory also refuses portable data dir.
    bad_new = tmp_path / "bad_vscode"
    (bad_new / "data").mkdir(parents=True)
    with pytest.raises(RuntimeError, match="Portable-mode trap"):
        mod.atomic_swap_directory(bad_new, paths.vscode_dir)


def test_seed_config_preserves_existing_and_reset_creates_backup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _load_module("install_ide_seed", _INSTALL_SCRIPT)
    paths = _make_paths(tmp_path, mod)
    monkeypatch.setattr(mod.shutil, "which", lambda name: "/usr/bin/zsh" if name == "zsh" else None)

    result = mod.seed_config(paths)
    assert result == {"argv": "seeded", "settings": "seeded"}
    assert stat.S_IMODE(paths.user_data_dir.stat().st_mode) == 0o700
    assert stat.S_IMODE(paths.extensions_dir.stat().st_mode) == 0o700
    assert stat.S_IMODE(paths.argv_path.stat().st_mode) == 0o600
    assert stat.S_IMODE(paths.settings_path.stat().st_mode) == 0o600

    argv = json.loads(paths.argv_path.read_text(encoding="utf-8"))
    assert argv == {
        "enable-crash-reporter": False,
        "enable-proposed-api": ["assistant-local.assistant-ide-agent"],
    }

    settings = json.loads(paths.settings_path.read_text(encoding="utf-8"))
    assert settings["workbench.colorTheme"] == "Default Dark Modern"
    assert settings["workbench.iconTheme"] == "material-icon-theme"
    assert settings["window.titleBarStyle"] == "custom"
    assert settings["workbench.panel.defaultLocation"] == "bottom"
    assert settings["workbench.panel.opensMaximized"] == "never"
    assert settings["workbench.sideBar.location"] == "left"
    assert settings["workbench.secondarySideBar.defaultVisibility"] == "visible"
    assert settings["terminal.integrated.defaultProfile.linux"] == "zsh"
    assert settings["terminal.integrated.shellIntegration.enabled"] is True
    assert settings["telemetry.telemetryLevel"] == "off"
    assert settings["extensions.autoUpdate"] is False
    assert settings["extensions.autoCheckUpdates"] is False
    assert settings["git.autoRepositoryDetection"] == "subFolders"
    assert settings["files.watcherExclude"] == {"**/vscode/**": True, "**/runtime/**": True}
    assert settings["search.exclude"] == {"**/vscode/**": True, "**/runtime/**": True}
    assert settings["assistantAgent.ipcSocketPath"] == str(paths.ipc_socket_path)

    # Customize settings.json and verify seed_config NEVER overwrites it.
    custom = {"editor.fontSize": 18, "custom.key": "keep-me"}
    paths.settings_path.write_text(json.dumps(custom, indent=2) + "\n", encoding="utf-8")
    second = mod.seed_config(paths, reset_settings=False)
    assert second == {"argv": "kept", "settings": "kept"}
    assert json.loads(paths.settings_path.read_text(encoding="utf-8")) == custom

    # --reset-settings backs up existing file first, then writes fresh defaults.
    reset = mod.seed_config(paths, reset_settings=True)
    assert reset == {"argv": "kept", "settings": "reset"}
    backups = sorted(paths.settings_path.parent.glob("settings.json.bak.*"))
    assert len(backups) == 1
    assert json.loads(backups[0].read_text(encoding="utf-8")) == custom
    assert json.loads(paths.settings_path.read_text(encoding="utf-8"))["window.titleBarStyle"] == (
        "custom"
    )


def test_build_vsix_is_deterministic_and_excludes_node_modules(tmp_path: Path) -> None:
    mod = _load_module("install_ide_vsix", _INSTALL_SCRIPT)
    ext_dir = tmp_path / "ext"
    _create_fake_extension(ext_dir)

    out_a = tmp_path / "a.vsix"
    out_b = tmp_path / "b.vsix"
    mod.build_vsix(ext_dir, out_a)
    mod.build_vsix(ext_dir, out_b)

    assert out_a.read_bytes() == out_b.read_bytes()

    with zipfile.ZipFile(out_a, "r") as zf:
        names = set(zf.namelist())
        assert {
            "[Content_Types].xml",
            "extension.vsixmanifest",
            "extension/package.json",
            "extension/media/icon.svg",
            "extension/dist/extension.js",
            "extension/dist/webview/index.html",
        }.issubset(names)
        assert not any("node_modules" in name for name in names)

        # Ensure both XML documents parse cleanly.
        ElementTree.fromstring(zf.read("[Content_Types].xml"))
        manifest_root = ElementTree.fromstring(zf.read("extension.vsixmanifest"))
        ns = {"v": "http://schemas.microsoft.com/developer/vsx-schema/2011"}
        identity = manifest_root.find(".//v:Identity", ns)
        assert identity is not None
        assert identity.attrib["Publisher"] == "assistant-local"
        assert identity.attrib["Id"] == "assistant-ide-agent"
        assert identity.attrib["Version"] == "0.1.0"


def test_install_starter_pack_installs_only_missing_and_keeps_user_extensions(
    tmp_path: Path,
) -> None:
    mod = _load_module("install_ide_starter", _INSTALL_SCRIPT)
    paths = _make_paths(tmp_path, mod)
    paths.codium_bin.parent.mkdir(parents=True, exist_ok=True)
    paths.codium_bin.write_text("#!/bin/sh\n", encoding="utf-8")

    commands: list[list[str]] = []

    def _fake_runner(
        cmd: list[str],
        *,
        check: bool = False,
        capture_output: bool = False,
        text: bool = False,
    ) -> subprocess.CompletedProcess[str]:
        del check, capture_output, text
        commands.append(cmd)
        if "--list-extensions" in cmd:
            return subprocess.CompletedProcess(
                cmd,
                0,
                stdout=("pkief.material-icon-theme\ncharliermarsh.ruff\nsomeone.custom-user-ext\n"),
                stderr="",
            )
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    installed_now = mod.install_starter_pack(paths, runner=_fake_runner)
    assert installed_now == [
        "astral-sh.ty",
        "rust-lang.rust-analyzer",
        "dbaeumer.vscode-eslint",
        "esbenp.prettier-vscode",
    ]
    assert not any("--uninstall-extension" in cmd for cmd in commands)
    assert not any("someone.custom-user-ext" in cmd for cmd in commands)


def test_install_and_uninstall_desktop_entry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _load_module("install_ide_desktop", _INSTALL_SCRIPT)
    paths = _make_paths(tmp_path, mod)
    db_calls: list[list[str]] = []

    monkeypatch.setattr(
        mod.shutil,
        "which",
        lambda name: (
            "/usr/bin/update-desktop-database" if name == "update-desktop-database" else None
        ),
    )

    def _fake_runner(cmd: list[str], *, check: bool = False) -> subprocess.CompletedProcess[str]:
        del check
        db_calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    mod.install_desktop(paths, runner=_fake_runner)
    assert paths.desktop_path.is_file()
    content = paths.desktop_path.read_text(encoding="utf-8")
    assert f"Exec={paths.launcher_path} %F" in content
    assert f"Icon={paths.icon_path}" in content
    assert "StartupWMClass=VSCodium" in content
    assert "Categories=Development;IDE;" in content
    assert "MimeType=inode/directory;text/plain;" in content
    assert db_calls == [["/usr/bin/update-desktop-database", str(paths.desktop_path.parent)]]

    mod.uninstall_desktop(paths, runner=_fake_runner)
    assert not paths.desktop_path.exists()
    assert len(db_calls) == 2


def test_maintain_runtime_protects_vscode_dirs(tmp_path: Path) -> None:
    maint = _load_module("maintain_runtime_vscode_guard", _MAINTAIN_SCRIPT)
    assert "vscode-data" in maint.PROTECTED_NAMES
    assert "vscode-extensions" in maint.PROTECTED_NAMES

    runtime_dir = tmp_path / "runtime"
    vscode_data = runtime_dir / "vscode-data"
    vscode_ext = runtime_dir / "vscode-extensions"
    for d in (vscode_data, vscode_ext):
        d.mkdir(parents=True)
        old_file = d / "keep.json"
        old_file.write_text("{}", encoding="utf-8")
        old_mtime = time.time() - (30 * 86400)
        os.utime(old_file, (old_mtime, old_mtime))

    with pytest.raises(RuntimeError, match="protected runtime path"):
        maint._assert_safe_delete_target(runtime_dir, vscode_data / "keep.json")
    with pytest.raises(RuntimeError, match="protected runtime path"):
        maint._assert_safe_delete_target(runtime_dir, vscode_ext / "keep.json")

    res = maint.cmd_cleanup(runtime_dir, days=1.0, apply=True)
    assert res["count"] == 0
    assert "vscode-data" in res["protected_paths"]
    assert "vscode-extensions" in res["protected_paths"]
    assert (vscode_data / "keep.json").exists()
    assert (vscode_ext / "keep.json").exists()
