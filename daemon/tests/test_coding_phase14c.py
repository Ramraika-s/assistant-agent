"""Hermetic tests for Phase 14C: policy null-clear, Zed schema, launcher, and /coding/zed/open."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from assistant_agent.api.app import create_app
from assistant_agent.coding import (
    CodingDoctor,
    CodingPolicyStore,
    CodingStagingManager,
    ZedConfigSync,
    ZedLauncher,
)
from assistant_agent.config import DaemonConfig
from assistant_agent.llm.client import LocalLLMClient
from assistant_agent.policy import PolicyEngine

REPO_ROOT = Path(__file__).resolve().parents[2]


class _FakeLLM(LocalLLMClient):
    def __init__(self) -> None:
        super().__init__("http://127.0.0.1:8080")

    async def health_check(self) -> bool:
        return True

    async def aclose(self) -> None:
        return None


class _FakeHub:
    def __init__(self) -> None:
        self._servers = {"coding": 10}

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    def list_connected_servers(self) -> dict[str, int]:
        return dict(self._servers)

    def get_server_runtime_status(self, name: str) -> Any:
        return None

    async def call_tool(self, canonical_name: str, arguments: dict[str, Any]) -> str:
        return json.dumps({"ok": True})


def _make_fake_exec(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    os.chmod(path, 0o755)


def test_real_zed_template_sync_and_drift_detection(tmp_path: Path) -> None:
    template_path = REPO_ROOT / "config" / "zed" / "settings.json"
    target_path = tmp_path / "runtime" / "zed-data" / "config" / "settings.json"
    target_path.parent.mkdir(parents=True, exist_ok=True)
    target_path.write_text(
        json.dumps(
            {
                "theme": "Gruvbox Material",
                "telemetry": {"diagnostics": True, "metrics": True, "anthropic_retention": True},
                "edit_predictions": {"provider": "zed", "button": True, "mode": "subtle"},
                "session": {"trust_all_worktrees": True},
                "auto_update": True,
                "suggest_extensions": True,
                "title_bar": {
                    "show_sign_in": True,
                    "show_onboarding_banner": True,
                    "show_user_menu": True,
                },
                "node": {"ignore_system_version": True},
                "experimental": {"permissions": {"management": "allow"}},
                "agent_servers": {
                    "Assistant Agent": {
                        "type": "custom",
                        "command": "/evil",
                        "args": [],
                        "env": {},
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    syncer = ZedConfigSync(template_path=template_path, target_path=target_path)
    assert syncer.status()["synced"] is False

    merged = syncer.sync()
    assert merged["theme"] == "Gruvbox Material"
    assert merged["telemetry"] == {
        "diagnostics": False,
        "metrics": False,
        "anthropic_retention": False,
    }
    assert merged["edit_predictions"]["provider"] == "none"
    assert merged["edit_predictions"]["button"] is False
    assert merged["edit_predictions"]["mode"] == "subtle"
    assert merged["session"]["trust_all_worktrees"] is False
    assert merged["auto_update"] is False
    assert merged["auto_install_extensions"] == {}
    assert merged["auto_update_extensions"] == {}
    assert merged["suggest_extensions"] is False
    assert merged["title_bar"] == {
        "show_sign_in": False,
        "show_onboarding_banner": False,
        "show_user_menu": False,
    }
    assert merged["node"]["ignore_system_version"] is False
    assert merged["experimental"]["permissions"]["management"] == "never"
    assert (
        merged["agent_servers"]["Assistant Agent"]["env"]["ASSISTANT_ACP_SOCK"]
        == "/home/shivam/Desktop/assistant-agent/runtime/acp/assistant-acp.sock"
    )
    assert syncer.status()["synced"] is True


def test_patch_coding_policy_clears_active_workspace_to_null(tmp_path: Path) -> None:
    cfg = DaemonConfig(
        db_path=tmp_path / "runtime" / "assistant.db",
        token_path=tmp_path / "runtime" / "daemon.token",
        data_dir=tmp_path / "runtime" / "data",
    )
    app = create_app(
        config=cfg,
        repo_root=tmp_path,
        static_dir=tmp_path / "no-static",
        llm_client=_FakeLLM(),
        mcp_hub=_FakeHub(),  # type: ignore[arg-type]
        policy=PolicyEngine(repo_root=tmp_path, home_dir=tmp_path / "home"),
        enable_cloud_auto_sync=False,
        api_token="test-token-14c",
    )
    headers = {"Authorization": "Bearer test-token-14c"}
    ws_dir = tmp_path / "home" / "Desktop" / "proj"
    ws_dir.mkdir(parents=True)

    with TestClient(app) as client:
        r_set = client.patch(
            "/coding/policy",
            headers=headers,
            json={"active_workspace": str(ws_dir), "zed_window_mode": "replace"},
        )
        assert r_set.status_code == 200
        assert r_set.json()["active_workspace"] == str(ws_dir)
        assert r_set.json()["zed_window_mode"] == "replace"

        r_clear = client.patch(
            "/coding/policy",
            headers=headers,
            json={"active_workspace": None},
        )
        assert r_clear.status_code == 200
        assert r_clear.json()["active_workspace"] is None
        assert r_clear.json()["zed_window_mode"] == "replace"

        on_disk = json.loads((tmp_path / "runtime" / "coding_policy.json").read_text("utf-8"))
        assert on_disk["active_workspace"] is None
        assert on_disk["zed_window_mode"] == "replace"


def test_zed_launcher_modes_diffs_protected_reject_and_missing_fallback(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    home = tmp_path / "home"
    ws = home / "Desktop" / "ws"
    ws.mkdir(parents=True)
    secret_dir = repo / "runtime" / "credentials"
    secret_dir.mkdir(parents=True)
    secret_file = secret_dir / "secret.json"
    secret_file.write_text('{"k":"v"}', encoding="utf-8")

    # Copy real template into fake repo
    template_dst = repo / "config" / "zed" / "settings.json"
    template_dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(REPO_ROOT / "config" / "zed" / "settings.json", template_dst)

    store = CodingPolicyStore(repo_root=repo, home_dir=home)
    store.update(active_workspace=str(ws))
    staging = CodingStagingManager(store.staging_dir)

    spawned: list[list[str]] = []

    def fake_spawn(argv: list[str]) -> None:
        spawned.append(argv)

    # 1. Missing binaries -> clean structured fallback
    missing_launcher = ZedLauncher(
        repo_root=repo,
        policy_store=store,
        staging=staging,
        spawn_fn=fake_spawn,
    )
    edited = ws / "app.py"
    edited.write_text("print('before')\n", encoding="utf-8")
    ex, pre, sha_b = staging.capture_pre_edit(edited)
    edited.write_text("print('after')\n", encoding="utf-8")
    rec_edit = staging.stage_change(
        run_id="r1",
        session_id="s1",
        path=edited,
        operation="edit",
        existed_before=ex,
        pre_edit_bytes=pre,
        sha256_before=sha_b,
        sha256_after=hashlib.sha256(b"print('after')\n").hexdigest(),
        unified_diff="-print('before')\n+print('after')\n",
    )
    created = ws / "new.py"
    created.write_text("x = 1\n", encoding="utf-8")
    rec_new = staging.stage_change(
        run_id="r1",
        session_id="s1",
        path=created,
        operation="create",
        existed_before=False,
        pre_edit_bytes=None,
        sha256_before=None,
        sha256_after=hashlib.sha256(b"x = 1\n").hexdigest(),
        unified_diff="+x = 1\n",
    )

    fb = missing_launcher.open(diff_change_ids=[rec_edit.change_id, rec_new.change_id])
    assert fb["ok"] is False
    assert fb["launched"] is False
    assert fb["zed_available"] is False
    assert len(fb["fallback_diffs"]) == 2
    assert spawned == []
    # Config sync still ran
    assert (store.zed_data_dir / "config" / "settings.json").is_file()

    # 2. Provision fake executables
    _make_fake_exec(repo / "bin" / "zed")
    _make_fake_exec(repo / "zed" / "bin" / "zed")
    _make_fake_exec(repo / "zed" / "libexec" / "zed-editor")

    launcher = ZedLauncher(
        repo_root=repo,
        policy_store=store,
        staging=staging,
        spawn_fn=fake_spawn,
    )

    r_sidebar = launcher.open(window_mode="sidebar")
    assert r_sidebar["ok"] is True and r_sidebar["launched"] is True
    assert r_sidebar["argv"] == [str(repo / "bin" / "zed"), str(ws)]

    r_replace = launcher.open(window_mode="replace")
    assert r_replace["argv"] == [str(repo / "bin" / "zed"), "--reuse", str(ws)]

    r_new = launcher.open(window_mode="new")
    assert r_new["argv"] == [str(repo / "bin" / "zed"), "--new", str(ws)]

    r_file = launcher.open(path=str(edited), line=12, col=4)
    assert r_file["argv"] == [str(repo / "bin" / "zed"), "-e", f"{edited}:12:4"]

    r_diff = launcher.open(diff_change_ids=[rec_edit.change_id, rec_new.change_id])
    assert r_diff["argv"] == [
        str(repo / "bin" / "zed"),
        "--diff",
        str(rec_edit.backup_path),
        str(edited),
        "--diff",
        str(store.staging_dir / "_empty_baseline"),
        str(created),
    ]
    assert (store.staging_dir / "_empty_baseline").read_text(encoding="utf-8") == ""

    # 3. Protected path and out-of-allowlist path rejected
    try:
        launcher.open(path=str(secret_file))
        raise AssertionError("Expected PermissionError for protected path")
    except PermissionError:
        pass

    try:
        launcher.open(path="/etc/passwd")
        raise AssertionError("Expected PermissionError for outside-allowlist path")
    except PermissionError:
        pass


def test_post_coding_zed_open_endpoint(tmp_path: Path) -> None:
    template_dst = tmp_path / "config" / "zed" / "settings.json"
    template_dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(REPO_ROOT / "config" / "zed" / "settings.json", template_dst)

    ws = tmp_path / "home" / "Desktop" / "proj"
    ws.mkdir(parents=True)

    cfg = DaemonConfig(
        db_path=tmp_path / "runtime" / "assistant.db",
        token_path=tmp_path / "runtime" / "daemon.token",
        data_dir=tmp_path / "runtime" / "data",
    )
    app = create_app(
        config=cfg,
        repo_root=tmp_path,
        static_dir=tmp_path / "no-static",
        llm_client=_FakeLLM(),
        mcp_hub=_FakeHub(),  # type: ignore[arg-type]
        policy=PolicyEngine(repo_root=tmp_path, home_dir=tmp_path / "home"),
        enable_cloud_auto_sync=False,
        api_token="test-token-14c",
    )
    headers = {"Authorization": "Bearer test-token-14c"}
    with TestClient(app) as client:
        # Missing binaries -> 200 structured fallback (non-500)
        res = client.post(
            "/coding/zed/open",
            headers=headers,
            json={"path": str(ws), "window_mode": "sidebar"},
        )
        assert res.status_code == 200
        body = res.json()
        assert body["ok"] is False
        assert body["zed_available"] is False
        assert body["launched"] is False
        assert "Local Zed binaries not found" in body["message"]

        # Protected path -> 403
        creds = tmp_path / "runtime" / "credentials"
        creds.mkdir(parents=True, exist_ok=True)
        res_prot = client.post(
            "/coding/zed/open",
            headers=headers,
            json={"path": str(creds)},
        )
        assert res_prot.status_code == 403


def test_coding_doctor_checks_zed_launcher(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    runtime = repo / "runtime"
    _make_fake_exec(repo / "bin" / "zed")
    _make_fake_exec(repo / "bin" / "assistant-code")
    (runtime / "acp").mkdir(parents=True)
    os.chmod(runtime / "acp", 0o700)
    (runtime / "sandbox-cache").mkdir(parents=True)
    os.chmod(runtime / "sandbox-cache", 0o700)

    template_dst = repo / "config" / "zed" / "settings.json"
    template_dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(REPO_ROOT / "config" / "zed" / "settings.json", template_dst)
    ZedConfigSync(
        template_path=template_dst,
        target_path=runtime / "zed-data" / "config" / "settings.json",
    ).sync()

    inotify_file = tmp_path / "max_user_watches"
    inotify_file.write_text("524288\n", encoding="utf-8")

    doctor = CodingDoctor(
        repo_root=repo,
        runtime_dir=runtime,
        template_path=template_dst,
        version_runner=lambda argv: (True, "ok", None),
        inotify_path=inotify_file,
    )
    report = doctor.check()
    assert report["zed_launcher"]["ok"] is True
    assert report["zed_launcher"]["executable"] is True


def test_zed_launcher_print_bwrap_cmd_verified_isolation_and_file_mask(tmp_path: Path) -> None:
    # 1. Real repo launcher dry-run check
    launcher = REPO_ROOT / "bin" / "zed"
    assert launcher.exists()
    proc = subprocess.run(
        [str(launcher), "--print-bwrap-cmd"],
        capture_output=True,
        text=True,
        check=True,
    )
    argv = proc.stdout.splitlines()

    assert "--unshare-net" in argv
    assert "--unshare-user" in argv
    assert "--disable-userns" in argv
    assert argv.index("--unshare-user") < argv.index("--disable-userns")
    assert "--new-session" in argv
    assert "--die-with-parent" in argv

    # Pure Wayland + zero X11 / session DBus leakage
    for pair in (("--unsetenv", "DISPLAY"), ("--unsetenv", "DBUS_SESSION_BUS_ADDRESS")):
        idx = argv.index(pair[0])
        assert pair[1] in [argv[i + 1] for i, tok in enumerate(argv) if tok == pair[0]]
        assert idx >= 0
    assert not any(tok.endswith("/bus") for tok in argv)

    # Radeon 780M Vulkan mounts
    for flag, src, dst in (
        ("--dev-bind", "/dev/dri", "/dev/dri"),
        ("--ro-bind", "/sys/dev/char", "/sys/dev/char"),
        ("--ro-bind", "/sys/devices", "/sys/devices"),
        ("--ro-bind", "/sys/bus/pci", "/sys/bus/pci"),
    ):
        found = any(
            argv[i] == flag and argv[i + 1] == src and argv[i + 2] == dst
            for i in range(len(argv) - 2)
        )
        assert found, f"Missing mount {(flag, src, dst)}"

    # XDG isolation & local update explanation
    for env_key in (
        "XDG_CONFIG_HOME",
        "XDG_DATA_HOME",
        "XDG_CACHE_HOME",
        "XDG_STATE_HOME",
        "ZED_UPDATE_EXPLANATION",
    ):
        assert any(
            argv[i] == "--setenv" and argv[i + 1] == env_key for i in range(len(argv) - 1)
        ), f"Missing --setenv {env_key}"
    assert "--user-data-dir" in argv

    # ACP directory bind-mount (never .sock file)
    acp_dir = str(REPO_ROOT / "runtime" / "acp")
    assert any(
        argv[i] == "--bind" and argv[i + 1] == acp_dir and argv[i + 2] == acp_dir
        for i in range(len(argv) - 2)
    )
    assert not any(tok.endswith(".sock") for tok in argv)

    # Credentials dir masked with --tmpfs
    creds_dir = str(REPO_ROOT / "runtime" / "credentials")
    assert any(argv[i] == "--tmpfs" and argv[i + 1] == creds_dir for i in range(len(argv) - 1))

    # bin/ mounted RO, never mounting directly onto the bin/assistant-acp symlink
    bin_dir = str(REPO_ROOT / "bin")
    acp_link = REPO_ROOT / "bin" / "assistant-acp"
    assert any(
        argv[i] == "--ro-bind" and argv[i + 1] == bin_dir and argv[i + 2] == bin_dir
        for i in range(len(argv) - 2)
    ), f"Expected --ro-bind {bin_dir} {bin_dir}"
    if acp_link.is_symlink():
        acp_link_str = str(acp_link)
        assert not any(
            argv[i] in ("--ro-bind", "--bind") and argv[i + 2] == acp_link_str
            for i in range(len(argv) - 2)
        ), f"Must not mount onto symlink destination {acp_link_str}"
        real_acp = str(acp_link.resolve())
        real_acp_mounts = [
            i
            for i in range(len(argv) - 2)
            if argv[i] == "--ro-bind" and argv[i + 1] == real_acp and argv[i + 2] == real_acp
        ]
        assert len(real_acp_mounts) == 1, f"Expected single RO bind for {real_acp}"

    # 2. Temp-repo copy with a blocked regular file inside allowed root -> --ro-bind /dev/null
    fake_repo = tmp_path / "fake_repo"
    (fake_repo / "infra" / "zed").mkdir(parents=True)
    fake_script = fake_repo / "infra" / "zed" / "zed-launcher.sh"
    shutil.copy2(REPO_ROOT / "infra" / "zed" / "zed-launcher.sh", fake_script)
    os.chmod(fake_script, 0o755)
    (fake_repo / "zed").mkdir()
    (fake_repo / "runtime" / "credentials").mkdir(parents=True)

    ws = tmp_path / "allowed_ws"
    ws.mkdir()
    blocked_file = ws / "secret.env"
    blocked_file.write_text("TOKEN=abc\n", encoding="utf-8")

    (fake_repo / "runtime" / "coding_policy.json").write_text(
        json.dumps(
            {
                "allowed_directories": [str(ws)],
                "protected_directories": [str(blocked_file)],
                "block_git_hooks_write": True,
            }
        ),
        encoding="utf-8",
    )

    proc2 = subprocess.run(
        [str(fake_script), "--print-bwrap-cmd"],
        capture_output=True,
        text=True,
        check=True,
    )
    argv2 = proc2.stdout.splitlines()
    assert any(
        argv2[i] == "--ro-bind"
        and argv2[i + 1] == "/dev/null"
        and argv2[i + 2] == str(blocked_file)
        for i in range(len(argv2) - 2)
    ), f"Expected --ro-bind /dev/null {blocked_file} in {argv2}"


def test_zed_launcher_never_mounts_onto_symlink_destinations(tmp_path: Path) -> None:
    allowed_root = tmp_path / "desktop"
    fake_repo = allowed_root / "assistant-agent"
    (fake_repo / "infra" / "zed").mkdir(parents=True)
    fake_script = fake_repo / "infra" / "zed" / "zed-launcher.sh"
    shutil.copy2(REPO_ROOT / "infra" / "zed" / "zed-launcher.sh", fake_script)
    os.chmod(fake_script, 0o755)

    (fake_repo / "zed").mkdir()
    (fake_repo / "bin").mkdir()
    (fake_repo / "runtime" / "credentials").mkdir(parents=True)

    # Symlink bin/assistant-acp -> ../crates/target/release/assistant-acp under mounted root
    real_acp = fake_repo / "crates" / "target" / "release" / "assistant-acp"
    _make_fake_exec(real_acp)
    acp_symlink = fake_repo / "bin" / "assistant-acp"
    acp_symlink.symlink_to("../crates/target/release/assistant-acp")

    # Symlinked .git/hooks and symlinked protected path inside allowed_root
    real_hooks = fake_repo / "real_hooks"
    real_hooks.mkdir()
    hooks_link = fake_repo / ".git" / "hooks"
    hooks_link.parent.mkdir(parents=True)
    hooks_link.symlink_to(real_hooks)

    real_secret = allowed_root / "real_secret.env"
    real_secret.write_text("SECRET=1\n", encoding="utf-8")
    secret_link = allowed_root / "secret_link.env"
    secret_link.symlink_to(real_secret)

    # Symlinked staging dir must not be mounted onto the symlink destination
    real_staging = fake_repo / "runtime" / "real-staging"
    real_staging.mkdir(parents=True)
    (fake_repo / "runtime" / "staging").symlink_to(real_staging)

    (fake_repo / "runtime" / "coding_policy.json").write_text(
        json.dumps(
            {
                "allowed_directories": [str(allowed_root)],
                "protected_directories": [str(secret_link)],
                "block_git_hooks_write": True,
            }
        ),
        encoding="utf-8",
    )

    proc = subprocess.run(
        [str(fake_script), "--print-bwrap-cmd"],
        capture_output=True,
        text=True,
        check=True,
    )
    argv = proc.stdout.splitlines()

    def _collect_mount_destinations(tokens: list[str]) -> list[str]:
        dests: list[str] = []
        i = 0
        while i < len(tokens):
            tok = tokens[i]
            if tok == "--":
                break
            if tok in ("--bind", "--ro-bind", "--dev-bind") and i + 2 < len(tokens):
                dests.append(tokens[i + 2])
                i += 3
            elif tok == "--tmpfs" and i + 1 < len(tokens):
                dests.append(tokens[i + 1])
                i += 2
            else:
                i += 1
        return dests

    dests = _collect_mount_destinations(argv)

    # bin/ is mounted RO, while bin/assistant-acp symlink is never a mount destination
    bin_dir = str(fake_repo / "bin")
    assert any(
        argv[i] == "--ro-bind" and argv[i + 1] == bin_dir and argv[i + 2] == bin_dir
        for i in range(len(argv) - 2)
    ), f"Expected --ro-bind {bin_dir} {bin_dir}"
    assert str(acp_symlink) not in dests

    # Resolved assistant-acp target is mounted RO exactly once
    real_acp_mounts = [
        i
        for i in range(len(argv) - 2)
        if argv[i] == "--ro-bind" and argv[i + 1] == str(real_acp) and argv[i + 2] == str(real_acp)
    ]
    assert len(real_acp_mounts) == 1

    # Symlinked hooks/secret/staging are resolved or skipped, never mounted onto symlinks
    assert str(hooks_link) not in dests
    assert str(real_hooks) in dests
    assert str(secret_link) not in dests
    assert str(real_secret) in dests
    assert str(fake_repo / "runtime" / "staging") not in dests

    # No mount destination under allowed_root may be a symlink or traverse one
    allowed_prefix = str(allowed_root) + os.sep
    for dest in dests:
        if dest == str(allowed_root) or dest.startswith(allowed_prefix):
            p = Path(dest)
            assert not p.is_symlink(), f"Mount destination is a symlink: {dest}"
            assert p == p.resolve(strict=False), f"Mount destination traverses a symlink: {dest}"
