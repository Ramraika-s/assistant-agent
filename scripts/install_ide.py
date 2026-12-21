#!/usr/bin/env python3
"""SHA-256 verified VSCodium installer, extension packager, config seeder & KDE desktop helper."""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.parse
import urllib.request
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape, quoteattr

REPO_ROOT = Path(__file__).resolve().parents[1]
VSCODIUM_RELEASES_API = "https://api.github.com/repos/VSCodium/vscodium/releases/latest"
VSCODIUM_TAG_API_TEMPLATE = (
    "https://api.github.com/repos/VSCodium/vscodium/releases/tags/{tag}"
)
USER_AGENT = "assistant-agent-install-ide/1.0"
TARBALL_ASSET_RE = re.compile(r"^VSCodium-linux-x64-.*\.tar\.gz$")
SHA256_HEX_RE = re.compile(r"^[0-9a-fA-F]{64}$")
VERSION_TAG_RE = re.compile(r"^[A-Za-z0-9._+-]+$")

EXTENSION_PUBLISHER = "assistant-local"
EXTENSION_NAME = "assistant-ide-agent"
EXTENSION_ID = f"{EXTENSION_PUBLISHER}.{EXTENSION_NAME}"

STARTER_PACK_EXTENSIONS: tuple[str, ...] = (
    "PKief.material-icon-theme",
    "charliermarsh.ruff",
    "astral-sh.ty",
    "rust-lang.rust-analyzer",
    "dbaeumer.vscode-eslint",
    "esbenp.prettier-vscode",
)

VSIX_MIME_TYPES: dict[str, str] = {
    ".css": "text/css",
    ".html": "text/html",
    ".js": "application/javascript",
    ".json": "application/json",
    ".map": "application/json",
    ".md": "text/markdown",
    ".mjs": "application/javascript",
    ".png": "image/png",
    ".svg": "image/svg+xml",
    ".ttf": "font/ttf",
    ".txt": "text/plain",
    ".vsixmanifest": "text/xml",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
    ".xml": "text/xml",
}

FIXED_ZIP_DATE = (1980, 1, 1, 0, 0, 0)
DEFAULT_USER_DATA_MODE = 0o700
DEFAULT_CONFIG_MODE = 0o600


@dataclass(frozen=True)
class IdePaths:
    repo_root: Path
    vscode_dir: Path
    runtime_dir: Path
    user_data_dir: Path
    extensions_dir: Path
    ipc_socket_path: Path
    agent_ui_dir: Path
    extension_dir: Path
    launcher_path: Path
    desktop_path: Path

    @property
    def codium_bin(self) -> Path:
        return self.vscode_dir / "bin" / "codium"

    @property
    def argv_path(self) -> Path:
        return self.user_data_dir / "argv.json"

    @property
    def settings_path(self) -> Path:
        return self.user_data_dir / "User" / "settings.json"

    @property
    def icon_path(self) -> Path:
        return self.extension_dir / "media" / "icon.svg"

    @classmethod
    def from_repo_root(
        cls,
        repo_root: Path = REPO_ROOT,
        *,
        xdg_data_home: Path | None = None,
    ) -> IdePaths:
        root = repo_root.resolve(strict=False)
        runtime_dir = root / "runtime"
        if xdg_data_home is None:
            env_xdg = os.environ.get("XDG_DATA_HOME", "").strip()
            data_home = Path(env_xdg) if env_xdg else Path.home() / ".local" / "share"
        else:
            data_home = xdg_data_home
        return cls(
            repo_root=root,
            vscode_dir=root / "vscode",
            runtime_dir=runtime_dir,
            user_data_dir=runtime_dir / "vscode-data",
            extensions_dir=runtime_dir / "vscode-extensions",
            ipc_socket_path=runtime_dir / "ipc" / "assistant-agent.sock",
            agent_ui_dir=root / "packages" / "agent-ui",
            extension_dir=root / "clients" / "vscode-extension",
            launcher_path=root / "bin" / "assistant-ide",
            desktop_path=data_home / "applications" / "assistant-ide.desktop",
        )


@dataclass(frozen=True)
class ReleaseInfo:
    tag_name: str
    tarball_name: str
    tarball_url: str
    sha256_name: str
    sha256_url: str


UrlOpenFn = Callable[..., Any]
SubprocessRunFn = Callable[..., subprocess.CompletedProcess[str]]


def _atomic_write_bytes(
    path: Path,
    content: bytes,
    *,
    mode: int = DEFAULT_CONFIG_MODE,
    dir_mode: int | None = None,
) -> None:
    if dir_mode is not None:
        path.parent.mkdir(mode=dir_mode, parents=True, exist_ok=True)
        os.chmod(path.parent, dir_mode)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)

    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_path, mode)
        os.replace(tmp_path, path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def _atomic_write_json(
    path: Path,
    payload: dict[str, Any],
    *,
    mode: int = DEFAULT_CONFIG_MODE,
    dir_mode: int | None = None,
) -> None:
    encoded = (json.dumps(payload, indent=2) + "\n").encode("utf-8")
    _atomic_write_bytes(path, encoded, mode=mode, dir_mode=dir_mode)


def assert_no_portable_data_dir(vscode_dir: Path) -> None:
    """Refuse VS Code Portable Mode (`<vscode>/data`) which overrides --user-data-dir."""
    portable_dir = vscode_dir / "data"
    if portable_dir.exists() or portable_dir.is_symlink():
        raise RuntimeError(
            f"Portable-mode trap detected at {portable_dir}; refusing to proceed "
            "because it silently overrides --user-data-dir and --extensions-dir."
        )


def ensure_runtime_dirs(paths: IdePaths, *, dry_run: bool = False) -> None:
    dirs = (paths.user_data_dir, paths.extensions_dir)
    if dry_run:
        for directory in dirs:
            print(f"[dry-run] mkdir -m 0700 -p {directory}")
        return
    for directory in dirs:
        directory.mkdir(mode=DEFAULT_USER_DATA_MODE, parents=True, exist_ok=True)
        os.chmod(directory, DEFAULT_USER_DATA_MODE)


def default_shell_profile() -> str:
    return "zsh" if shutil.which("zsh") is not None else "bash"


def build_default_argv_config() -> dict[str, Any]:
    return {
        "enable-crash-reporter": False,
        "enable-proposed-api": [EXTENSION_ID],
    }


def build_default_settings_config(
    ipc_socket_path: Path,
    *,
    shell_profile: str | None = None,
) -> dict[str, Any]:
    resolved_shell = (
        shell_profile if shell_profile is not None else default_shell_profile()
    )
    return {
        "workbench.colorTheme": "Default Dark Modern",
        "workbench.iconTheme": "material-icon-theme",
        "window.titleBarStyle": "custom",
        "workbench.panel.defaultLocation": "bottom",
        "workbench.panel.opensMaximized": "never",
        "workbench.sideBar.location": "left",
        "workbench.secondarySideBar.defaultVisibility": "visible",
        "terminal.integrated.defaultProfile.linux": resolved_shell,
        "terminal.integrated.shellIntegration.enabled": True,
        "telemetry.telemetryLevel": "off",
        "extensions.autoUpdate": False,
        "extensions.autoCheckUpdates": False,
        "git.autoRepositoryDetection": "subFolders",
        "files.watcherExclude": {
            "**/vscode/**": True,
            "**/runtime/**": True,
        },
        "search.exclude": {
            "**/vscode/**": True,
            "**/runtime/**": True,
        },
        "assistantAgent.ipcSocketPath": str(ipc_socket_path),
    }


def _backup_settings_file(settings_path: Path) -> Path:
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    candidate = settings_path.parent / f"{settings_path.name}.bak.{stamp}"
    counter = 1
    while candidate.exists():
        candidate = (
            settings_path.parent / f"{settings_path.name}.bak.{stamp}.{counter:02d}"
        )
        counter += 1
    _atomic_write_bytes(candidate, settings_path.read_bytes(), mode=DEFAULT_CONFIG_MODE)
    return candidate


def seed_config(
    paths: IdePaths,
    *,
    reset_settings: bool = False,
    dry_run: bool = False,
) -> dict[str, str]:
    """Seed argv.json and User/settings.json only when absent (unless reset_settings=True)."""
    ensure_runtime_dirs(paths, dry_run=dry_run)
    user_dir = paths.settings_path.parent
    result: dict[str, str] = {}

    if dry_run:
        if paths.argv_path.exists():
            print(f"[dry-run] keep existing {paths.argv_path}")
            result["argv"] = "kept"
        else:
            print(f"[dry-run] seed {paths.argv_path}")
            result["argv"] = "would_seed"

        if paths.settings_path.exists() and not reset_settings:
            print(f"[dry-run] keep existing {paths.settings_path}")
            result["settings"] = "kept"
        elif paths.settings_path.exists() and reset_settings:
            print(f"[dry-run] backup and re-seed {paths.settings_path}")
            result["settings"] = "would_reset"
        else:
            print(f"[dry-run] seed {paths.settings_path}")
            result["settings"] = "would_seed"
        return result

    user_dir.mkdir(mode=DEFAULT_USER_DATA_MODE, parents=True, exist_ok=True)
    os.chmod(user_dir, DEFAULT_USER_DATA_MODE)

    if paths.argv_path.exists():
        result["argv"] = "kept"
    else:
        _atomic_write_json(
            paths.argv_path, build_default_argv_config(), mode=DEFAULT_CONFIG_MODE
        )
        print(f"Seeded {paths.argv_path}")
        result["argv"] = "seeded"

    if paths.settings_path.exists() and not reset_settings:
        result["settings"] = "kept"
    else:
        if paths.settings_path.exists() and reset_settings:
            backup_path = _backup_settings_file(paths.settings_path)
            print(f"Backed up existing settings to {backup_path}")
            result["settings"] = "reset"
        else:
            result["settings"] = "seeded"
        _atomic_write_json(
            paths.settings_path,
            build_default_settings_config(paths.ipc_socket_path),
            mode=DEFAULT_CONFIG_MODE,
        )
        print(f"Wrote default settings to {paths.settings_path}")

    return result


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(65536):
            digest.update(chunk)
    return digest.hexdigest()


def parse_sha256_text(text: str, *, expected_filename: str | None = None) -> str:
    """Parse an official `.sha256` checksum file strictly."""
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        parts = line.split(maxsplit=1)
        digest = parts[0].strip()
        if SHA256_HEX_RE.fullmatch(digest) is None:
            continue
        if len(parts) == 2 and expected_filename is not None:
            listed_name = parts[1].strip().lstrip("*").strip()
            if listed_name and Path(listed_name).name != expected_filename:
                raise RuntimeError(
                    f"Checksum file lists {listed_name!r}, expected {expected_filename!r}."
                )
        return digest.lower()
    raise RuntimeError("No valid SHA-256 digest found in checksum file.")


def verify_sha256(file_path: Path, expected_hex: str) -> str:
    normalized = expected_hex.strip().lower()
    if SHA256_HEX_RE.fullmatch(normalized) is None:
        raise ValueError(f"Invalid expected SHA-256 digest: {expected_hex!r}")
    actual = sha256_file(file_path)
    if not hmac.compare_digest(actual, normalized):
        raise RuntimeError(
            f"SHA-256 mismatch for {file_path.name}: expected {normalized}, got {actual}"
        )
    return actual


def _default_urlopen(request: urllib.request.Request, *, timeout: float = 60.0) -> Any:
    return urllib.request.urlopen(request, timeout=timeout)


def _fetch_bytes(
    url: str,
    *,
    accept: str = "*/*",
    urlopen_fn: UrlOpenFn = _default_urlopen,
    timeout: float = 60.0,
) -> bytes:
    if not url.startswith("https://"):
        raise ValueError(f"Refusing non-HTTPS URL: {url!r}")
    req = urllib.request.Request(
        url,
        headers={
            "Accept": accept,
            "User-Agent": USER_AGENT,
        },
    )
    with urlopen_fn(req, timeout=timeout) as resp:
        return resp.read()


def _download_file(
    url: str,
    dest_path: Path,
    *,
    urlopen_fn: UrlOpenFn = _default_urlopen,
    timeout: float = 300.0,
) -> None:
    if not url.startswith("https://"):
        raise ValueError(f"Refusing non-HTTPS URL: {url!r}")
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    with urlopen_fn(req, timeout=timeout) as resp, dest_path.open("wb") as handle:
        shutil.copyfileobj(resp, handle, length=65536)


def resolve_release_assets(
    version: str | None = None,
    *,
    urlopen_fn: UrlOpenFn = _default_urlopen,
) -> ReleaseInfo:
    if version is None:
        api_url = VSCODIUM_RELEASES_API
    else:
        cleaned = version.strip()
        if not cleaned or VERSION_TAG_RE.fullmatch(cleaned) is None or ".." in cleaned:
            raise ValueError(f"Invalid VSCodium version tag: {version!r}")
        encoded_tag = urllib.parse.quote(cleaned, safe="._+-")
        api_url = VSCODIUM_TAG_API_TEMPLATE.format(tag=encoded_tag)

    payload = json.loads(
        _fetch_bytes(
            api_url,
            accept="application/vnd.github+json",
            urlopen_fn=urlopen_fn,
            timeout=60.0,
        ).decode("utf-8")
    )
    if not isinstance(payload, dict):
        raise TypeError("Unexpected GitHub release response payload.")

    tag_name = str(payload.get("tag_name") or "").strip()
    assets = payload.get("assets")
    if not isinstance(assets, list):
        raise TypeError("GitHub release payload missing assets list.")

    tarball_matches = [
        asset
        for asset in assets
        if isinstance(asset, dict)
        and isinstance(asset.get("name"), str)
        and TARBALL_ASSET_RE.fullmatch(asset["name"]) is not None
    ]
    if len(tarball_matches) != 1:
        names = [a.get("name") for a in tarball_matches]
        raise RuntimeError(
            f"Expected exactly 1 Linux x64 tarball asset in release {tag_name!r}, found {names!r}"
        )

    tarball_asset = tarball_matches[0]
    tarball_name = str(tarball_asset["name"])
    tarball_url = str(tarball_asset.get("browser_download_url") or "")
    sha_name = f"{tarball_name}.sha256"

    sha_matches = [
        asset
        for asset in assets
        if isinstance(asset, dict) and asset.get("name") == sha_name
    ]
    if len(sha_matches) != 1:
        raise RuntimeError(
            f"Missing official checksum asset {sha_name!r} in release {tag_name!r}."
        )
    sha_url = str(sha_matches[0].get("browser_download_url") or "")

    if not tarball_url.startswith("https://") or not sha_url.startswith("https://"):
        raise RuntimeError("Release asset URLs must use HTTPS.")

    return ReleaseInfo(
        tag_name=tag_name or tarball_name,
        tarball_name=tarball_name,
        tarball_url=tarball_url,
        sha256_name=sha_name,
        sha256_url=sha_url,
    )


def _validate_tar_member(member: tarfile.TarInfo, dest_dir: Path) -> None:
    member_path = Path(member.name)
    if member_path.is_absolute() or ".." in member_path.parts:
        raise RuntimeError(f"Unsafe tar member path rejected: {member.name!r}")
    if member.isdev() or member.isfifo():
        raise RuntimeError(f"Unsupported special tar member rejected: {member.name!r}")
    resolved_dest = dest_dir.resolve(strict=False)
    target = (resolved_dest / member_path).resolve(strict=False)
    if target != resolved_dest and not target.is_relative_to(resolved_dest):
        raise RuntimeError(f"Tar member escapes staging directory: {member.name!r}")
    if member.issym() or member.islnk():
        link_path = Path(member.linkname)
        if link_path.is_absolute():
            raise RuntimeError(
                f"Absolute symlink/hardlink rejected in tar: {member.name!r} -> {member.linkname!r}"
            )
        link_base = resolved_dest if member.islnk() else target.parent
        link_target = (link_base / link_path).resolve(strict=False)
        if link_target != resolved_dest and not link_target.is_relative_to(
            resolved_dest
        ):
            raise RuntimeError(
                f"Escaping link rejected in tar: {member.name!r} -> {member.linkname!r}"
            )


def safe_extract_tar_gz(tarball_path: Path, staging_dir: Path) -> Path:
    """Safely extract a VSCodium tarball and return the root containing `bin/codium`."""
    staging_dir.mkdir(parents=True, exist_ok=True)
    with tarfile.open(tarball_path, "r:gz") as archive:
        members = archive.getmembers()
        for member in members:
            _validate_tar_member(member, staging_dir)
        archive.extractall(staging_dir, members=members, filter="data")

    if (staging_dir / "bin" / "codium").exists():
        extracted_root = staging_dir
    else:
        children = [entry for entry in staging_dir.iterdir() if entry.is_dir()]
        if len(children) == 1 and (children[0] / "bin" / "codium").exists():
            extracted_root = children[0]
        else:
            raise RuntimeError(
                f"Extracted VSCodium archive in {staging_dir} does not contain bin/codium."
            )

    assert_no_portable_data_dir(extracted_root)
    return extracted_root


def atomic_swap_directory(new_dir: Path, target_dir: Path) -> None:
    """Atomically replace `target_dir` with `new_dir` (same filesystem)."""
    assert_no_portable_data_dir(new_dir)
    target_dir.parent.mkdir(parents=True, exist_ok=True)

    if not target_dir.exists() and not target_dir.is_symlink():
        os.rename(new_dir, target_dir)
        return

    backup_dir = Path(
        tempfile.mkdtemp(prefix=f".{target_dir.name}.old.", dir=target_dir.parent)
    )
    os.rmdir(backup_dir)
    os.rename(target_dir, backup_dir)
    try:
        os.rename(new_dir, target_dir)
    except Exception:
        if not target_dir.exists() and backup_dir.exists():
            os.rename(backup_dir, target_dir)
        raise
    shutil.rmtree(backup_dir)


def install_or_update_ide(
    paths: IdePaths,
    *,
    version: str | None = None,
    dry_run: bool = False,
    urlopen_fn: UrlOpenFn = _default_urlopen,
) -> ReleaseInfo | None:
    if paths.vscode_dir.exists() or paths.vscode_dir.is_symlink():
        assert_no_portable_data_dir(paths.vscode_dir)

    if dry_run:
        target_label = version if version is not None else "latest"
        print(
            f"[dry-run] resolve VSCodium Linux x64 release ({target_label}), "
            "download tarball + .sha256, verify SHA-256, extract, verify no data/ dir, "
            f"atomically swap into {paths.vscode_dir}"
        )
        return None

    release = resolve_release_assets(version, urlopen_fn=urlopen_fn)
    print(f"Resolved VSCodium {release.tag_name}: {release.tarball_name}")

    paths.vscode_dir.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(
        prefix=".vscodium-stage.", dir=paths.vscode_dir.parent
    ) as tmp_str:
        stage_root = Path(tmp_str)
        tarball_path = stage_root / release.tarball_name
        sha_path = stage_root / release.sha256_name
        extract_dir = stage_root / "extract"

        print(f"Downloading checksum {release.sha256_name}...")
        _download_file(
            release.sha256_url, sha_path, urlopen_fn=urlopen_fn, timeout=60.0
        )
        expected_sha = parse_sha256_text(
            sha_path.read_text(encoding="utf-8"),
            expected_filename=release.tarball_name,
        )

        print(f"Downloading {release.tarball_name}...")
        _download_file(
            release.tarball_url, tarball_path, urlopen_fn=urlopen_fn, timeout=300.0
        )
        actual_sha = verify_sha256(tarball_path, expected_sha)
        print(f"SHA-256 verified OK: {actual_sha}")

        extracted_root = safe_extract_tar_gz(tarball_path, extract_dir)
        atomic_swap_directory(extracted_root, paths.vscode_dir)
        print(f"Installed VSCodium {release.tag_name} -> {paths.vscode_dir}")

    return release


def _content_types_xml(extensions: set[str]) -> bytes:
    lines = [
        '<?xml version="1.0" encoding="utf-8"?>',
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">',
    ]
    for ext in sorted(extensions):
        clean_ext = ext.lstrip(".").lower()
        if not clean_ext:
            continue
        mime = VSIX_MIME_TYPES.get(f".{clean_ext}", "application/octet-stream")
        lines.append(
            f"  <Default Extension={quoteattr(clean_ext)} ContentType={quoteattr(mime)} />"
        )
    lines.append("</Types>")
    return ("\n".join(lines) + "\n").encode("utf-8")


def _extension_vsixmanifest(manifest: dict[str, Any]) -> bytes:
    publisher = str(manifest.get("publisher") or "").strip()
    name = str(manifest.get("name") or "").strip()
    version = str(manifest.get("version") or "").strip()
    if not publisher or not name or not version:
        raise ValueError("package.json must define publisher, name, and version.")

    display_name = str(manifest.get("displayName") or name)
    description = str(manifest.get("description") or "")
    engines = manifest.get("engines")
    vscode_engine = (
        str(engines.get("vscode") or "*") if isinstance(engines, dict) else "*"
    )
    categories_raw = manifest.get("categories")
    categories = (
        ",".join(str(item) for item in categories_raw if isinstance(item, str))
        if isinstance(categories_raw, list)
        else ""
    )

    xml_lines = [
        '<?xml version="1.0" encoding="utf-8"?>',
        (
            '<PackageManifest Version="2.0.0" '
            'xmlns="http://schemas.microsoft.com/developer/vsx-schema/2011">'
        ),
        "  <Metadata>",
        (
            f'    <Identity Language="en-US" Id={quoteattr(name)} '
            f"Version={quoteattr(version)} Publisher={quoteattr(publisher)} />"
        ),
        f"    <DisplayName>{escape(display_name)}</DisplayName>",
        f'    <Description xml:space="preserve">{escape(description)}</Description>',
        f"    <Categories>{escape(categories)}</Categories>",
        "    <Properties>",
        f'      <Property Id="Microsoft.VisualStudio.Code.Engine" Value={quoteattr(vscode_engine)} />',
        '      <Property Id="Microsoft.VisualStudio.Code.ExtensionDependencies" Value="" />',
        '      <Property Id="Microsoft.VisualStudio.Code.ExtensionPack" Value="" />',
        '      <Property Id="Microsoft.VisualStudio.Code.ExtensionKind" Value="workspace" />',
        "    </Properties>",
        "  </Metadata>",
        "  <Installation>",
        '    <InstallationTarget Id="Microsoft.VisualStudio.Code" />',
        "  </Installation>",
        "  <Dependencies />",
        "  <Assets>",
        (
            '    <Asset Type="Microsoft.VisualStudio.Code.Manifest" '
            'Path="extension/package.json" Addressable="true" />'
        ),
    ]
    if (
        "icon" in manifest
        and isinstance(manifest["icon"], str)
        and manifest["icon"].strip()
    ):
        icon_arc = f"extension/{manifest['icon'].lstrip('./')}"
        xml_lines.append(
            f'    <Asset Type="Microsoft.VisualStudio.Services.Icons.Default" '
            f'Path={quoteattr(icon_arc)} Addressable="true" />'
        )
    xml_lines.extend(
        [
            "  </Assets>",
            "</PackageManifest>",
        ]
    )
    return ("\n".join(xml_lines) + "\n").encode("utf-8")


def _collect_vsix_files(extension_dir: Path) -> list[tuple[str, Path]]:
    package_json = extension_dir / "package.json"
    if not package_json.is_file():
        raise FileNotFoundError(f"Missing extension manifest: {package_json}")
    dist_entry = extension_dir / "dist" / "extension.js"
    if not dist_entry.is_file():
        raise FileNotFoundError(
            f"Missing built extension bundle: {dist_entry} (run pnpm build first)"
        )

    entries: list[tuple[str, Path]] = [("extension/package.json", package_json)]
    for subdir_name in ("media", "dist"):
        subdir = extension_dir / subdir_name
        if not subdir.is_dir():
            continue
        for root, dirs, files in os.walk(subdir, followlinks=False):
            dirs.sort()
            root_path = Path(root)
            for fname in sorted(files):
                fpath = root_path / fname
                if fpath.is_symlink() or not fpath.is_file():
                    continue
                rel_posix = fpath.relative_to(extension_dir).as_posix()
                entries.append((f"extension/{rel_posix}", fpath))

    entries.sort(key=lambda item: item[0])
    return entries


def _write_deterministic_zip_bytes(
    zf: zipfile.ZipFile, arcname: str, data: bytes
) -> None:
    info = zipfile.ZipInfo(filename=arcname, date_time=FIXED_ZIP_DATE)
    info.compress_type = zipfile.ZIP_DEFLATED
    info.create_system = 3  # Unix
    info.external_attr = 0o100644 << 16
    zf.writestr(info, data)


def build_vsix(extension_dir: Path, output_path: Path) -> Path:
    """Package a deterministic local `.vsix` without node_modules."""
    package_json_path = extension_dir / "package.json"
    manifest = json.loads(package_json_path.read_text(encoding="utf-8"))
    if not isinstance(manifest, dict):
        raise TypeError(f"Invalid package.json object in {extension_dir}")

    file_entries = _collect_vsix_files(extension_dir)
    extensions: set[str] = {".vsixmanifest"}
    for arcname, _ in file_entries:
        suffix = Path(arcname).suffix.lower()
        if suffix:
            extensions.add(suffix)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{output_path.name}.", suffix=".tmp", dir=output_path.parent
    )
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        with zipfile.ZipFile(
            tmp_path, mode="w", compression=zipfile.ZIP_DEFLATED
        ) as zf:
            _write_deterministic_zip_bytes(
                zf, "[Content_Types].xml", _content_types_xml(extensions)
            )
            _write_deterministic_zip_bytes(
                zf, "extension.vsixmanifest", _extension_vsixmanifest(manifest)
            )
            for arcname, fpath in file_entries:
                _write_deterministic_zip_bytes(zf, arcname, fpath.read_bytes())
        os.chmod(tmp_path, DEFAULT_CONFIG_MODE)
        os.replace(tmp_path, output_path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise

    return output_path


def _codium_base_args(paths: IdePaths) -> list[str]:
    return [
        str(paths.codium_bin),
        "--user-data-dir",
        str(paths.user_data_dir),
        "--extensions-dir",
        str(paths.extensions_dir),
    ]


def _ensure_codium_exists(paths: IdePaths) -> None:
    if not paths.codium_bin.is_file():
        raise FileNotFoundError(
            f"VSCodium binary not found at {paths.codium_bin}. "
            "Run `python3 scripts/install_ide.py` first."
        )


def rebuild_extension(
    paths: IdePaths,
    *,
    dry_run: bool = False,
    runner: SubprocessRunFn = subprocess.run,
) -> None:
    ensure_runtime_dirs(paths, dry_run=dry_run)
    typecheck_cmd = ["pnpm", "--dir", str(paths.agent_ui_dir), "typecheck"]
    build_cmd = ["pnpm", "--dir", str(paths.extension_dir), "build"]
    if dry_run:
        print(f"[dry-run] {' '.join(typecheck_cmd)}")
        print(f"[dry-run] {' '.join(build_cmd)}")
        print(f"[dry-run] package deterministic .vsix from {paths.extension_dir}")
        print(
            "[dry-run] "
            + " ".join(
                [
                    *_codium_base_args(paths),
                    "--install-extension",
                    "<temp.vsix>",
                    "--force",
                ]
            )
        )
        return

    _ensure_codium_exists(paths)
    runner(typecheck_cmd, check=True)
    runner(build_cmd, check=True)

    with tempfile.TemporaryDirectory(prefix="assistant-vsix-") as tmp_str:
        manifest = json.loads(
            (paths.extension_dir / "package.json").read_text(encoding="utf-8")
        )
        version = str(manifest.get("version") or "0.0.0")
        vsix_path = Path(tmp_str) / f"{EXTENSION_ID}-{version}.vsix"
        build_vsix(paths.extension_dir, vsix_path)
        install_cmd = [
            *_codium_base_args(paths),
            "--install-extension",
            str(vsix_path),
            "--force",
        ]
        runner(install_cmd, check=True)
    print(f"Installed local extension {EXTENSION_ID}")


def list_extensions(
    paths: IdePaths,
    *,
    show_versions: bool = False,
    runner: SubprocessRunFn = subprocess.run,
) -> list[str]:
    _ensure_codium_exists(paths)
    cmd = [*_codium_base_args(paths), "--list-extensions"]
    if show_versions:
        cmd.append("--show-versions")
    proc = runner(cmd, check=True, capture_output=True, text=True)
    return [line.strip() for line in proc.stdout.splitlines() if line.strip()]


def install_starter_pack(
    paths: IdePaths,
    *,
    dry_run: bool = False,
    runner: SubprocessRunFn = subprocess.run,
) -> list[str]:
    ensure_runtime_dirs(paths, dry_run=dry_run)
    if dry_run:
        for ext_id in STARTER_PACK_EXTENSIONS:
            print(f"[dry-run] ensure starter-pack extension installed: {ext_id}")
        return list(STARTER_PACK_EXTENSIONS)

    _ensure_codium_exists(paths)
    installed = list_extensions(paths, show_versions=False, runner=runner)
    installed_lower = {ext.lower() for ext in installed}

    newly_installed: list[str] = []
    for ext_id in STARTER_PACK_EXTENSIONS:
        if ext_id.lower() in installed_lower:
            print(f"Already installed (kept): {ext_id}")
            continue
        cmd = [*_codium_base_args(paths), "--install-extension", ext_id]
        print(f"Installing starter-pack extension: {ext_id}")
        runner(cmd, check=True)
        newly_installed.append(ext_id)
    return newly_installed


def _quote_desktop_exec_arg(path: Path) -> str:
    raw = str(path)
    if any(ch in raw for ch in (" ", "\t", '"', "'", "\\", "$", "`")):
        escaped = raw.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    return raw


def build_desktop_entry(paths: IdePaths) -> str:
    exec_cmd = f"{_quote_desktop_exec_arg(paths.launcher_path)} %F"
    lines = [
        "[Desktop Entry]",
        "Type=Application",
        "Version=1.0",
        "Name=Assistant IDE",
        "GenericName=AI Code Editor",
        "Comment=Local-first VSCodium with Assistant Agent",
        f"Exec={exec_cmd}",
        f"Icon={paths.icon_path}",
        "Terminal=false",
        "Categories=Development;IDE;",
        "MimeType=inode/directory;text/plain;",
        "StartupNotify=true",
        "StartupWMClass=VSCodium",
    ]
    return "\n".join(lines) + "\n"


def _refresh_desktop_database(
    applications_dir: Path,
    *,
    runner: SubprocessRunFn = subprocess.run,
) -> None:
    update_bin = shutil.which("update-desktop-database")
    if update_bin is not None:
        runner([update_bin, str(applications_dir)], check=False)


def install_desktop(
    paths: IdePaths,
    *,
    dry_run: bool = False,
    runner: SubprocessRunFn = subprocess.run,
) -> None:
    if dry_run:
        print(f"[dry-run] write desktop entry {paths.desktop_path}")
        if shutil.which("update-desktop-database") is not None:
            print(f"[dry-run] update-desktop-database {paths.desktop_path.parent}")
        return

    entry = build_desktop_entry(paths).encode("utf-8")
    _atomic_write_bytes(paths.desktop_path, entry, mode=0o644)
    _refresh_desktop_database(paths.desktop_path.parent, runner=runner)
    print(f"Installed desktop entry -> {paths.desktop_path}")


def uninstall_desktop(
    paths: IdePaths,
    *,
    dry_run: bool = False,
    runner: SubprocessRunFn = subprocess.run,
) -> None:
    if dry_run:
        print(f"[dry-run] remove desktop entry {paths.desktop_path}")
        if shutil.which("update-desktop-database") is not None:
            print(f"[dry-run] update-desktop-database {paths.desktop_path.parent}")
        return

    if paths.desktop_path.exists() or paths.desktop_path.is_symlink():
        paths.desktop_path.unlink()
        print(f"Removed desktop entry {paths.desktop_path}")
    else:
        print(f"Desktop entry not present: {paths.desktop_path}")
    if paths.desktop_path.parent.is_dir():
        _refresh_desktop_database(paths.desktop_path.parent, runner=runner)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Install and maintain local VSCodium, starter-pack extensions, "
            "assistant-ide-agent VSIX, first-launch config, and KDE desktop entry."
        )
    )
    parser.add_argument(
        "--update-ide",
        action="store_true",
        help="Download, SHA-256 verify, and atomically swap VSCodium Linux x64 into ./vscode/.",
    )
    parser.add_argument(
        "--version",
        type=str,
        default=None,
        help="Optional pinned VSCodium release tag to use with --update-ide or fresh install.",
    )
    parser.add_argument(
        "--rebuild-extension",
        action="store_true",
        help="Typecheck @assistant-agent/ui, build extension, package .vsix, and --force install.",
    )
    parser.add_argument(
        "--install-starter-pack",
        action="store_true",
        help="Install only missing extensions from the audited Open VSX starter pack.",
    )
    parser.add_argument(
        "--seed-config",
        action="store_true",
        help="Seed runtime/vscode-data/{argv.json,User/settings.json} if missing.",
    )
    parser.add_argument(
        "--reset-settings",
        action="store_true",
        help="Backup existing settings.json to settings.json.bak.<ts> before re-seeding defaults.",
    )
    parser.add_argument(
        "--install-desktop",
        action="store_true",
        help="Install ~/.local/share/applications/assistant-ide.desktop.",
    )
    parser.add_argument(
        "--uninstall-desktop",
        action="store_true",
        help="Remove ~/.local/share/applications/assistant-ide.desktop.",
    )
    parser.add_argument(
        "--list-extensions",
        action="store_true",
        help="Print installed extensions with versions.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print planned actions without downloading or mutating disk.",
    )
    return parser


def main(
    argv: list[str] | None = None,
    *,
    paths: IdePaths | None = None,
    urlopen_fn: UrlOpenFn = _default_urlopen,
    runner: SubprocessRunFn = subprocess.run,
) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.install_desktop and args.uninstall_desktop:
        parser.error(
            "--install-desktop and --uninstall-desktop are mutually exclusive."
        )

    if args.version is not None and not (
        args.update_ide
        or not (
            args.rebuild_extension
            or args.install_starter_pack
            or args.seed_config
            or args.reset_settings
            or args.list_extensions
            or args.uninstall_desktop
        )
    ):
        parser.error("--version is only valid with --update-ide or default install.")

    resolved_paths = paths if paths is not None else IdePaths.from_repo_root()
    explicit_mode = any(
        (
            args.update_ide,
            args.rebuild_extension,
            args.install_starter_pack,
            args.seed_config,
            args.reset_settings,
            args.list_extensions,
            args.uninstall_desktop,
        )
    )

    try:
        if args.list_extensions:
            if args.dry_run:
                print(
                    "[dry-run] "
                    + " ".join(
                        [
                            *_codium_base_args(resolved_paths),
                            "--list-extensions",
                            "--show-versions",
                        ]
                    )
                )
            else:
                for line in list_extensions(
                    resolved_paths, show_versions=True, runner=runner
                ):
                    print(line)
            return 0

        if not explicit_mode:
            ensure_runtime_dirs(resolved_paths, dry_run=args.dry_run)
            if not resolved_paths.codium_bin.is_file():
                install_or_update_ide(
                    resolved_paths,
                    version=args.version,
                    dry_run=args.dry_run,
                    urlopen_fn=urlopen_fn,
                )
            else:
                assert_no_portable_data_dir(resolved_paths.vscode_dir)
                print(f"VSCodium already installed at {resolved_paths.vscode_dir}")
            seed_config(resolved_paths, reset_settings=False, dry_run=args.dry_run)
            install_starter_pack(resolved_paths, dry_run=args.dry_run, runner=runner)
            rebuild_extension(resolved_paths, dry_run=args.dry_run, runner=runner)
        else:
            if args.update_ide:
                install_or_update_ide(
                    resolved_paths,
                    version=args.version,
                    dry_run=args.dry_run,
                    urlopen_fn=urlopen_fn,
                )
            if args.seed_config or args.reset_settings:
                seed_config(
                    resolved_paths,
                    reset_settings=args.reset_settings,
                    dry_run=args.dry_run,
                )
            if args.install_starter_pack:
                install_starter_pack(
                    resolved_paths, dry_run=args.dry_run, runner=runner
                )
            if args.rebuild_extension:
                rebuild_extension(resolved_paths, dry_run=args.dry_run, runner=runner)

        if args.install_desktop:
            install_desktop(resolved_paths, dry_run=args.dry_run, runner=runner)
        elif args.uninstall_desktop:
            uninstall_desktop(resolved_paths, dry_run=args.dry_run, runner=runner)
    except (
        OSError,
        ValueError,
        TypeError,
        RuntimeError,
        subprocess.CalledProcessError,
        tarfile.TarError,
        zipfile.BadZipFile,
        json.JSONDecodeError,
    ) as exc:
        sys.stderr.write(f"ERROR: {exc}\n")
        return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
