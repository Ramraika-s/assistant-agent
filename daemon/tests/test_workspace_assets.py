"""Hermetic tests for per-session workspace attachments, GitHub cloning, and context injection."""

from __future__ import annotations

import stat
import struct
import subprocess
import zlib
from pathlib import Path
from typing import Any

import pymupdf
import pytest
from fastapi.testclient import TestClient

from assistant_agent.api import create_app
from assistant_agent.config import DaemonConfig, ModelProfile
from assistant_agent.llm import LLMResponse
from assistant_agent.policy import PolicyEngine
from assistant_agent.storage import Database
from assistant_agent.workspace import (
    WorkspaceAssetsService,
    WorkspaceValidationError,
    build_repo_tree,
    parse_github_repo_url,
)

TEST_API_TOKEN = "workspace-assets-test-token"
AUTH_HEADERS = {"Authorization": f"Bearer {TEST_API_TOKEN}"}


def _make_png(width: int = 20, height: int = 16) -> bytes:
    raw = bytearray()
    row = b"\x00" + (b"\x20\x90\xe0" * width)
    for _ in range(height):
        raw.extend(row)

    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(bytes(raw)))
        + chunk(b"IEND", b"")
    )


class _CapturingLLM:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def health_check(self) -> bool:
        return True

    async def chat_completion(
        self,
        profile: ModelProfile,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        max_tokens: int | None = None,
        reasoning_effort: str | None = None,
    ) -> LLMResponse:
        self.calls.append(
            {
                "profile": profile.model,
                "messages": messages,
                "tools": tools,
                "reasoning_effort": reasoning_effort,
            }
        )
        return LLMResponse(
            content="Workspace context received.",
            reasoning_content=None,
            tool_calls=(),
            model=profile.model,
            usage={"prompt_tokens": 120, "completion_tokens": 12, "total_tokens": 132},
        )


class _EmptyHub:
    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    def list_connected_servers(self) -> dict[str, int]:
        return {}

    def list_openai_tools(
        self, allowed_canonical_names: set[str] | None = None
    ) -> list[dict[str, Any]]:
        return []

    async def call_tool(self, canonical_name: str, arguments: dict[str, Any]) -> str:
        return "{}"


def test_parse_github_repo_url_accepts_and_rejects_strictly() -> None:
    p1 = parse_github_repo_url("https://github.com/octocat/Hello-World")
    assert p1.owner == "octocat"
    assert p1.repo == "Hello-World"
    assert p1.slug == "octocat__Hello-World"
    assert p1.normalized_https_url == "https://github.com/octocat/Hello-World.git"
    assert p1.is_ssh is False

    p2 = parse_github_repo_url("https://github.com/octocat/Hello-World.git/")
    assert p2.slug == "octocat__Hello-World"

    with pytest.raises(WorkspaceValidationError):
        parse_github_repo_url("git@github.com:octocat/Hello-World.git", allow_private_auth=False)

    p_ssh = parse_github_repo_url(
        "git@github.com:octocat/Hello-World.git",
        allow_private_auth=True,
    )
    assert p_ssh.is_ssh is True
    assert p_ssh.clone_url == "git@github.com:octocat/Hello-World.git"

    for bad_url in (
        "",
        "https://gitlab.com/octocat/Hello-World",
        "http://github.com/octocat/Hello-World",
        "https://github.com/octocat/../etc",
        "https://github.com/octocat/repo?foo=bar",
        "https://github.com/octocat/repo;rm -rf /",
        "https://user:pass@github.com/octocat/repo",
        "-c core.hooksPath=/tmp/evil",
    ):
        with pytest.raises(WorkspaceValidationError):
            parse_github_repo_url(bad_url, allow_private_auth=True)


def test_session_attachments_pdf_md_png_context_injection_and_delete(tmp_path: Path) -> None:
    runtime_dir = tmp_path / "runtime"
    llm = _CapturingLLM()
    cfg = DaemonConfig(
        db_path=runtime_dir / "assistant_agent.db",
        token_path=runtime_dir / "daemon.token",
        uploads_dir=runtime_dir / "uploads",
        skills_dir=tmp_path / "skills",
        data_dir=tmp_path / "data",
    )
    app = create_app(
        config=cfg,
        repo_root=tmp_path,
        policy=PolicyEngine(home_dir=tmp_path, repo_root=tmp_path),
        llm_client=llm,  # type: ignore[arg-type]
        mcp_hub=_EmptyHub(),  # type: ignore[arg-type]
        api_token=TEST_API_TOKEN,
    )

    with TestClient(app) as client:
        sess = client.post(
            "/sessions",
            headers=AUTH_HEADERS,
            json={"title": "Workspace Files", "model_profile": "primary"},
        )
        assert sess.status_code == 201
        sid = sess.json()["id"]

        # 1. Real PDF
        pdf_doc = pymupdf.open()
        page = pdf_doc.new_page()
        page.insert_text((72, 72), "Workspace PDF Token: ALPHA-84B")
        pdf_bytes = pdf_doc.tobytes()
        pdf_doc.close()

        r_pdf = client.post(
            f"/sessions/{sid}/attachments/file",
            headers=AUTH_HEADERS,
            files={"file": ("report.pdf", pdf_bytes, "application/pdf")},
        )
        assert r_pdf.status_code == 201, r_pdf.text
        pdf_att = r_pdf.json()
        assert pdf_att["file_type"] == "pdf"
        assert "ALPHA-84B" in pdf_att["extracted_preview"]
        assert stat.S_IMODE(Path(pdf_att["abs_path"]).stat().st_mode) == 0o600

        # 2. Markdown + PNG
        r_md = client.post(
            f"/sessions/{sid}/attachments/file",
            headers=AUTH_HEADERS,
            files={"file": ("notes.md", b"# Design\nUse Wayland portals.\n", "text/markdown")},
        )
        assert r_md.status_code == 201
        md_att = r_md.json()

        r_png = client.post(
            f"/sessions/{sid}/attachments/file",
            headers=AUTH_HEADERS,
            files={"file": ("diagram.png", _make_png(), "image/png")},
        )
        assert r_png.status_code == 201
        png_att = r_png.json()
        assert png_att["is_image"] is True

        # 3. Inspect session workspace & global attachments
        r_ws = client.get(f"/sessions/{sid}/workspace", headers=AUTH_HEADERS)
        assert r_ws.status_code == 200
        assert len(r_ws.json()["attachments"]) == 3

        r_all = client.get("/workspace/attachments", headers=AUTH_HEADERS)
        assert r_all.status_code == 200
        assert r_all.json()["total"] == 3
        assert r_all.json()["attachments"][0]["session_title"] == "Workspace Files"

        # 4. Orchestrator injects workspace docs + vision__inspect_image hint for GPT-OSS
        r_chat = client.post(
            f"/sessions/{sid}/chat",
            headers=AUTH_HEADERS,
            json={"content": "Summarize the workspace attachments.", "model_profile": "primary"},
        )
        assert r_chat.status_code == 200, r_chat.text
        sent_messages = llm.calls[-1]["messages"]
        last_user = next(m for m in reversed(sent_messages) if m["role"] == "user")
        user_text = str(last_user["content"])
        assert "[Session Workspace Context]" in user_text
        assert "ALPHA-84B" in user_text
        assert "Use Wayland portals." in user_text
        assert f'vision__inspect_image(path="{png_att["abs_path"]}")' in user_text

        # 5. Delete via session route & global route removes disk file + DB row
        r_del1 = client.delete(
            f"/sessions/{sid}/attachments/{pdf_att['id']}",
            headers=AUTH_HEADERS,
        )
        assert r_del1.status_code == 200
        assert not Path(pdf_att["abs_path"]).exists()

        r_del2 = client.delete(
            f"/workspace/attachments/{md_att['id']}",
            headers=AUTH_HEADERS,
        )
        assert r_del2.status_code == 200
        assert not Path(md_att["abs_path"]).exists()

        r_ws_after = client.get(f"/sessions/{sid}/workspace", headers=AUTH_HEADERS)
        assert [a["id"] for a in r_ws_after.json()["attachments"]] == [png_att["id"]]


def test_build_repo_tree_skips_ignored_dirs_and_truncates(tmp_path: Path) -> None:
    repo = tmp_path / "sample_repo"
    (repo / ".git").mkdir(parents=True)
    (repo / ".git" / "config").write_text("[core]\n", encoding="utf-8")
    (repo / "node_modules" / "pkg").mkdir(parents=True)
    (repo / "node_modules" / "pkg" / "index.js").write_text("x", encoding="utf-8")
    (repo / ".venv" / "bin").mkdir(parents=True)
    (repo / ".venv" / "bin" / "python").write_text("x", encoding="utf-8")
    (repo / "__pycache__").mkdir()
    (repo / "__pycache__" / "a.pyc").write_bytes(b"123")
    (repo / "src").mkdir()
    (repo / "src" / "main.py").write_text("print('hi')\n", encoding="utf-8")
    (repo / "README.md").write_text("# Sample\n", encoding="utf-8")

    res = build_repo_tree(repo, max_entries=50)
    assert res.truncated is False
    assert res.file_count == 2
    assert res.dir_count == 1
    assert "src/" in res.tree_text
    assert "main.py" in res.tree_text
    assert "README.md" in res.tree_text
    for skipped in (".git", "node_modules", ".venv", "__pycache__"):
        assert skipped not in res.tree_text

    trunc = build_repo_tree(repo, max_entries=2)
    assert trunc.truncated is True
    assert "more entries omitted" in trunc.tree_text


def test_github_clone_shallow_full_private_gate_unshallow_and_orchestrator(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SSH_AUTH_SOCK", "/tmp/fake-ssh.sock")
    monkeypatch.setenv("GH_TOKEN", "ghp_secret_test")

    runtime_dir = tmp_path / "runtime"
    captured_cmds: list[tuple[list[str], dict[str, str]]] = []
    clone_mode_state = {"fail_private": False}

    def fake_runner(
        cmd: list[str], *, env: dict[str, str], timeout: int
    ) -> subprocess.CompletedProcess[str]:
        captured_cmds.append((list(cmd), dict(env)))
        if "clone" in cmd:
            if clone_mode_state["fail_private"]:
                return subprocess.CompletedProcess(
                    cmd,
                    128,
                    stdout="",
                    stderr=(
                        "fatal: could not read Username for 'https://github.com': "
                        "terminal prompts disabled"
                    ),
                )
            target = Path(cmd[-1])
            (target / "src").mkdir(parents=True, exist_ok=True)
            (target / "src" / "app.py").write_text("def run():\n    return 1\n", encoding="utf-8")
            (target / "README.md").write_text("# Demo Repo\n", encoding="utf-8")
            (target / "node_modules").mkdir(exist_ok=True)
            (target / "node_modules" / "skip.js").write_text("skip", encoding="utf-8")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        if "rev-parse" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout="main\n", stderr="")
        if "fetch" in cmd and "--unshallow" in cmd:
            repo_dir = Path(cmd[2])
            (repo_dir / "CHANGELOG.md").write_text("# Full History\n", encoding="utf-8")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    llm = _CapturingLLM()
    cfg = DaemonConfig(
        db_path=runtime_dir / "assistant_agent.db",
        token_path=runtime_dir / "daemon.token",
        uploads_dir=runtime_dir / "uploads",
        skills_dir=tmp_path / "skills",
        data_dir=tmp_path / "data",
    )
    with Database(cfg.db_path) as pre_db:
        svc = WorkspaceAssetsService(
            db=pre_db,
            runtime_dir=runtime_dir,
            repo_root=tmp_path,
            subprocess_runner=fake_runner,
        )
        assert svc.repos_dir == (runtime_dir / "workspace" / "repos").resolve()

    app = create_app(
        config=cfg,
        repo_root=tmp_path,
        policy=PolicyEngine(home_dir=tmp_path, repo_root=tmp_path),
        llm_client=llm,  # type: ignore[arg-type]
        mcp_hub=_EmptyHub(),  # type: ignore[arg-type]
        api_token=TEST_API_TOKEN,
    )

    with TestClient(app) as client:
        # Inject our fake_runner onto the app's live WorkspaceAssetsService
        app.state.daemon.workspace_assets._subprocess_runner = fake_runner

        sess = client.post(
            "/sessions",
            headers=AUTH_HEADERS,
            json={"title": "Repo Session", "model_profile": "primary"},
        )
        sid = sess.json()["id"]

        # 1. Private-repo auth gate -> 403 private_repo_auth_required
        clone_mode_state["fail_private"] = True
        r_priv = client.post(
            "/workspace/repos/clone",
            headers=AUTH_HEADERS,
            json={
                "repo_url": "https://github.com/octocat/private-repo",
                "session_id": sid,
                "allow_private_auth": False,
            },
        )
        assert r_priv.status_code == 403, r_priv.text
        assert r_priv.json()["code"] == "private_repo_auth_required"
        last_cmd, last_env = captured_cmds[-1]
        assert "-c" in last_cmd and "core.hooksPath=/dev/null" in last_cmd
        assert "protocol.file.allow=never" in last_cmd
        assert "credential.helper=" in last_cmd
        assert "--depth" in last_cmd and "--single-branch" in last_cmd
        assert "SSH_AUTH_SOCK" not in last_env
        assert "GH_TOKEN" not in last_env

        # 2. Shallow clone succeeds
        clone_mode_state["fail_private"] = False
        r_shallow = client.post(
            "/workspace/repos/clone",
            headers=AUTH_HEADERS,
            json={
                "repo_url": "https://github.com/octocat/hello-world",
                "session_id": sid,
                "full_clone": False,
            },
        )
        assert r_shallow.status_code == 201, r_shallow.text
        repo_data = r_shallow.json()
        repo_id = repo_data["id"]
        assert repo_data["is_full_clone"] is False
        assert repo_data["branch"] == "main"
        assert "src/" in repo_data["tree_text"]
        assert "node_modules" not in repo_data["tree_text"]
        assert sid in repo_data["linked_session_ids"]

        # 3. Orchestrator injects repo tree + local path into prompt
        r_chat = client.post(
            f"/sessions/{sid}/chat",
            headers=AUTH_HEADERS,
            json={"content": "Inspect the cloned repo tree.", "model_profile": "primary"},
        )
        assert r_chat.status_code == 200
        sent = llm.calls[-1]["messages"]
        user_text = str(next(m for m in reversed(sent) if m["role"] == "user")["content"])
        assert "octocat/hello-world" in user_text
        assert repo_data["local_path"] in user_text
        assert "app.py" in user_text

        # 4. Unshallow upgrades shallow -> full & rebuilds tree
        r_unsh = client.post(f"/workspace/repos/{repo_id}/unshallow", headers=AUTH_HEADERS)
        assert r_unsh.status_code == 200, r_unsh.text
        assert r_unsh.json()["is_full_clone"] is True
        assert "CHANGELOG.md" in r_unsh.json()["tree_text"]

        # 5. Full clone flag omits --depth 1
        r_full = client.post(
            "/workspace/repos/clone",
            headers=AUTH_HEADERS,
            json={
                "repo_url": "https://github.com/octocat/full-repo",
                "full_clone": True,
                "allow_private_auth": True,
            },
        )
        assert r_full.status_code == 201
        full_cmd, full_env = next(
            (c, e)
            for c, e in reversed(captured_cmds)
            if "clone" in c and "full-repo" in " ".join(c)
        )
        assert "--depth" not in full_cmd
        assert full_env.get("GH_TOKEN") == "ghp_secret_test"

        # 6. Detach from session keeps clone on disk; delete removes disk + DB
        r_det = client.delete(f"/sessions/{sid}/repos/{repo_id}", headers=AUTH_HEADERS)
        assert r_det.status_code == 200
        assert r_det.json()["detached"] is True
        assert Path(repo_data["local_path"]).is_dir()

        r_del = client.delete(f"/workspace/repos/{repo_id}", headers=AUTH_HEADERS)
        assert r_del.status_code == 200
        assert not Path(repo_data["local_path"]).exists()
        assert client.get("/workspace/repos", headers=AUTH_HEADERS).json()["total"] == 1
