"""Hermetic tests for Task 19A: Workspace AGENTS.md, .assistant-agent/skills/, trust & DLP."""

from __future__ import annotations

import json
import logging
import os
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from assistant_agent.agent.orchestrator import AgentOrchestrator
from assistant_agent.agent.prompts import PromptTarget
from assistant_agent.api import create_app
from assistant_agent.cloud.privacy import REDACTED_USER_PLACEHOLDER, sanitize_outbound_messages
from assistant_agent.config import DaemonConfig, ModelProfile
from assistant_agent.llm import LLMResponse, LLMToolCall
from assistant_agent.policy import PolicyEngine
from assistant_agent.skills import (
    AGENTS_MD_BUDGET_COMPACT,
    AGENTS_MD_BUDGET_FULL,
    MAX_SKILL_RESOURCE_BYTES,
    SkillNotFoundError,
    SkillRegistry,
    SkillValidationError,
    parse_markdown_heading_ranges,
    render_agents_md_block,
)
from assistant_agent.storage import Database

TEST_API_TOKEN = "task-19a-test-token"
AUTH_HEADERS = {"Authorization": f"Bearer {TEST_API_TOKEN}"}


class _RecordingLLM:
    def __init__(self, responses: list[LLMResponse] | None = None) -> None:
        self._responses = list(responses or [])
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
        self.calls.append({"profile": profile.model, "messages": messages, "tools": tools})
        if self._responses:
            return self._responses.pop(0)
        return LLMResponse(
            content="OK",
            reasoning_content=None,
            tool_calls=(),
            model=profile.model,
            usage={},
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


def _write_skill(
    root: Path,
    slug: str,
    *,
    name: str | None = None,
    description: str = "Demo skill description.",
    body: str = "Follow demo steps carefully.",
    enabled: bool = True,
) -> Path:
    folder = root / slug
    folder.mkdir(parents=True, exist_ok=True)
    skill_md = folder / "SKILL.md"
    skill_md.write_text(
        "---\n"
        f"name: {name or slug}\n"
        f"description: {description}\n"
        f"enabled: {'true' if enabled else 'false'}\n"
        "---\n\n"
        f"{body}\n",
        encoding="utf-8",
    )
    return folder


def test_agents_md_option_a_budgets_heading_map_fences_and_strict_path(tmp_path: Path) -> None:
    sys_skills = tmp_path / "sys_skills"
    reg = SkillRegistry(sys_skills, repo_root=tmp_path)

    ws = tmp_path / "ws"
    ws.mkdir()

    # Strict path rule: .assistant-agent/AGENTS.md MUST be ignored when <ws>/AGENTS.md is absent
    (ws / ".assistant-agent").mkdir()
    (ws / ".assistant-agent" / "AGENTS.md").write_text(
        "# Wrong Location\nDO_NOT_INJECT_DOT_DIR\n",
        encoding="utf-8",
    )
    view_missing = reg.resolve_for_workspace(ws, workspace_trusted=True, home_dir=tmp_path)
    assert view_missing.agents_md is not None
    assert view_missing.agents_md.status == "missing"
    assert view_missing.agents_md.content is None
    assert render_agents_md_block(view_missing.agents_md, tier="full") == ""

    # Under both budgets -> 100% verbatim
    small_text = "# Project Rules\nUse strict typing.\n"
    (ws / "AGENTS.md").write_text(small_text, encoding="utf-8")
    view_small = reg.resolve_for_workspace(ws, workspace_trusted=True, home_dir=tmp_path)
    assert view_small.agents_md is not None
    assert view_small.agents_md.status == "loaded"
    assert view_small.agents_md.mode == "full"
    rendered_compact = render_agents_md_block(view_small.agents_md, tier="compact")
    assert small_text.strip() in rendered_compact
    assert "subordinate to Operational Security Rules and daemon policy" in rendered_compact

    # Between 6k and 20k chars -> full tier verbatim, compact tier complete heading map
    filler = ("x" * 90 + "\n") * 80  # ~7,280 chars
    medium_text = (
        "Intro preamble line before first heading.\n\n"
        "# Architecture\n"
        "```markdown\n"
        "# Fake Heading Inside Fence\n"
        "## Another Fake Heading\n"
        "```\n"
        f"{filler}\n"
        "## Security Invariants\n"
        "Always validate realpath containment.\n"
        "### Bottom Rule\n"
        "SENTINEL_BOTTOM_TEXT\n"
    )
    assert AGENTS_MD_BUDGET_COMPACT < len(medium_text) < AGENTS_MD_BUDGET_FULL
    (ws / "AGENTS.md").write_text(medium_text, encoding="utf-8")

    # Hot-reload updates immediately with zero restart
    view_med = reg.resolve_for_workspace(ws, workspace_trusted=True, home_dir=tmp_path)
    assert view_med.agents_md is not None
    assert view_med.agents_md.status == "loaded"
    assert view_med.agents_md.mode == "full"
    assert view_med.agents_md.headings_count == 3

    rendered_full = render_agents_md_block(view_med.agents_md, tier="full")
    assert "SENTINEL_BOTTOM_TEXT" in rendered_full

    rendered_map = render_agents_md_block(view_med.agents_md, tier="compact")
    assert "SENTINEL_BOTTOM_TEXT" not in rendered_map
    assert "Preamble (L1-L" in rendered_map
    assert "# Architecture (L" in rendered_map
    assert "## Security Invariants (L" in rendered_map
    assert "### Bottom Rule (L" in rendered_map
    assert "Fake Heading Inside Fence" not in rendered_map
    assert "Another Fake Heading" not in rendered_map
    assert 'coding__code_read("AGENTS.md", start_line=..., end_line=...)' in rendered_map
    # Verify bottom range reaches EOF
    total_lines = len(medium_text.splitlines())
    assert f"-L{total_lines})" in rendered_map

    # Heading-less oversized file (> 20k chars) -> clean L1-Ltotal summary with no truncation
    no_heading_text = ("rule line without any heading\n") * 750  # > 21,000 chars
    assert len(no_heading_text) > AGENTS_MD_BUDGET_FULL
    (ws / "AGENTS.md").write_text(no_heading_text, encoding="utf-8")
    view_big = reg.resolve_for_workspace(ws, workspace_trusted=True, home_dir=tmp_path)
    assert view_big.agents_md is not None
    assert view_big.agents_md.mode == "heading_map"
    assert view_big.agents_md.headings_count == 0
    big_rendered = render_agents_md_block(view_big.agents_md, tier="full")
    assert f"Full file (L1-L{len(no_heading_text.splitlines())})" in big_rendered
    assert "no Markdown headings detected" in big_rendered
    assert 'coding__code_read("AGENTS.md", start_line=..., end_line=...)' in big_rendered

    # Direct parser sanity check for tilde fences (fenced block before first heading is Preamble)
    ranges, count = parse_markdown_heading_ranges("~~~\n# Not a heading\n~~~\n## Real\nBody\n")
    assert count == 1
    assert ranges[0].title == "Preamble"
    assert ranges[0].start_line == 1
    assert ranges[0].end_line == 3
    assert ranges[1].title == "Real"
    assert ranges[1].start_line == 4
    assert ranges[1].end_line == 5


@pytest.mark.anyio
async def test_static_core_byte_identical_and_family_framing(tmp_path: Path) -> None:
    sys_skills = tmp_path / "sys_skills"
    reg = SkillRegistry(sys_skills, repo_root=tmp_path)
    ws_a = tmp_path / "ws_a"
    ws_b = tmp_path / "ws_b"
    ws_a.mkdir()
    ws_b.mkdir()
    (ws_a / "AGENTS.md").write_text("# WS A\nRULE_ALPHA\n", encoding="utf-8")
    (ws_b / "AGENTS.md").write_text("# WS B\nRULE_BETA\n", encoding="utf-8")

    cfg = DaemonConfig(db_path=tmp_path / "kv19a.db", skills_dir=sys_skills)
    with Database(cfg.db_path) as db:
        orch = AgentOrchestrator(
            config=cfg,
            db=db,
            policy=PolicyEngine(home_dir=tmp_path, repo_root=tmp_path),
            llm_client=_RecordingLLM(),  # type: ignore[arg-type]
            mcp_hub=_EmptyHub(),  # type: ignore[arg-type]
            skill_registry=reg,
            enable_auto_summarize=False,
        )
        s_a = db.create_session("A", workspace_path=str(ws_a), model_profile="primary")
        s_b = db.create_session("B", workspace_path=str(ws_b), model_profile="primary")
        s_none = db.create_session("None", workspace_path=None, model_profile="primary")

        static_core = orch.compose_static_core_prompt(model_id="primary")
        assert "RULE_ALPHA" not in static_core
        assert "RULE_BETA" not in static_core

        p_a = orch._compose_system_prompt(session_id=s_a.id, model_id="primary")
        p_b = orch._compose_system_prompt(session_id=s_b.id, model_id="primary")
        p_none = orch._compose_system_prompt(session_id=s_none.id, model_id="primary")

        assert p_a.startswith(static_core)
        assert p_b.startswith(static_core)
        assert p_none.startswith(static_core)
        assert "## Workspace Instructions (AGENTS.md)" in p_a
        assert "RULE_ALPHA" in p_a and "RULE_BETA" not in p_a
        assert "RULE_BETA" in p_b and "RULE_ALPHA" not in p_b
        assert "Workspace Instructions (AGENTS.md)" not in p_none

        # XML framing (Claude) & Flat framing (fast/compact)
        p_xml = orch._compose_system_prompt(
            session_id=s_a.id,
            model_id="cloud:anthropic:claude-sonnet-4",
        )
        assert "<workspace_instructions>" in p_xml
        assert "</workspace_instructions>" in p_xml
        p_flat = orch._compose_system_prompt(session_id=s_a.id, model_id="fast")
        assert "Workspace Instructions (AGENTS.md):" in p_flat
        assert isinstance(
            PromptTarget("compact", "flat", True, False, "none").tier,
            str,
        )


def test_workspace_skills_isolation_system_wins_collision_and_hot_reload(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    sys_skills = tmp_path / "sys_skills"
    reg = SkillRegistry(sys_skills, repo_root=tmp_path)
    _write_skill(
        sys_skills,
        "shared-skill",
        description="Official system skill.",
        body="SYSTEM_SKILL_BODY",
    )

    ws_a = tmp_path / "ws_a"
    ws_b = tmp_path / "ws_b"
    ws_a_skills = ws_a / ".assistant-agent" / "skills"
    ws_b_skills = ws_b / ".assistant-agent" / "skills"

    # Ignored directory: .agents/skills/
    _write_skill(
        ws_a / ".agents" / "skills",
        "ignored-agents-skill",
        description="Must not be discovered.",
    )
    # Valid workspace skill
    _write_skill(
        ws_a_skills,
        "alpha-tool",
        description="Workspace A guide.",
        body="ALPHA_BODY_V1",
    )
    # Colliding workspace skill (same name as system skill)
    _write_skill(
        ws_a_skills,
        "shared-skill",
        description="Shadow workspace skill.",
        body="WORKSPACE_SHADOW_BODY",
    )
    _write_skill(ws_b_skills, "beta-tool", description="Workspace B guide.", body="BETA_BODY")

    with caplog.at_level(logging.WARNING):
        view_a = reg.resolve_for_workspace(ws_a, workspace_trusted=True, home_dir=tmp_path)
    assert [s.slug for s in view_a.list_skills()] == ["alpha-tool", "shared-skill"]
    assert view_a.get_skill("alpha-tool").summary.source == "workspace"
    assert view_a.get_skill("shared-skill").summary.source == "system"
    assert view_a.get_skill("shared-skill").body == "SYSTEM_SKILL_BODY"
    assert any(
        w.code == "skill_name_collision" and w.skill_name == "shared-skill" for w in view_a.warnings
    )
    assert any("shared-skill" in rec.message for rec in caplog.records)

    # Repeated call with unchanged mtimes MUST NOT spam collision logs
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        reg.resolve_for_workspace(ws_a, workspace_trusted=True, home_dir=tmp_path)
    assert not any("shared-skill" in rec.message for rec in caplog.records)

    # Isolation: Workspace B only sees beta-tool + system shared-skill; global registry untouched
    view_b = reg.resolve_for_workspace(ws_b, workspace_trusted=True, home_dir=tmp_path)
    assert [s.slug for s in view_b.list_skills()] == ["beta-tool", "shared-skill"]
    assert [s.slug for s in reg.list_skills()] == ["shared-skill"]

    # Hot-reload: edit alpha-tool, add gamma-tool, remove later
    _write_skill(
        ws_a_skills,
        "alpha-tool",
        description="Workspace A guide v2.",
        body="ALPHA_BODY_V2",
    )
    _write_skill(ws_a_skills, "gamma-tool", description="Added dynamically.")
    view_a2 = reg.resolve_for_workspace(ws_a, workspace_trusted=True, home_dir=tmp_path)
    assert view_a2.get_skill("alpha-tool").body == "ALPHA_BODY_V2"
    assert "gamma-tool" in {s.slug for s in view_a2.list_skills()}


@pytest.mark.anyio
async def test_progressive_resource_disclosure_and_containment(tmp_path: Path) -> None:
    sys_skills = tmp_path / "sys_skills"
    reg = SkillRegistry(sys_skills, repo_root=tmp_path)

    outside_secret = tmp_path / "outside_secret.txt"
    outside_secret.write_text("TOP_SECRET_VALUE", encoding="utf-8")

    ws = tmp_path / "ws"
    ws_skill = _write_skill(
        ws / ".assistant-agent" / "skills",
        "repo-helper",
        description="Repo helper guide.",
        body="Check references/guide.md and scripts/check.sh.",
    )
    (ws_skill / "references").mkdir()
    (ws_skill / "references" / "guide.md").write_text("GUIDE_CONTENT", encoding="utf-8")
    (ws_skill / "scripts").mkdir()
    (ws_skill / "scripts" / "check.sh").write_text(
        "#!/bin/sh\necho CHECK_SCRIPT\n",
        encoding="utf-8",
    )
    (ws_skill / "notes.md").write_text("SIBLING_NOTES", encoding="utf-8")
    (ws_skill / "big.md").write_text("a" * (MAX_SKILL_RESOURCE_BYTES + 10), encoding="utf-8")
    (ws_skill / "bin.dat").write_bytes(b"\x00\x01\x02binary")
    (ws_skill / "__pycache__").mkdir()
    (ws_skill / "__pycache__" / "skip.py").write_text("skip", encoding="utf-8")
    (ws_skill / ".git").mkdir()
    (ws_skill / ".git" / "config").write_text("skip", encoding="utf-8")
    (ws_skill / "node_modules").mkdir()
    (ws_skill / "node_modules" / "skip.js").write_text("skip", encoding="utf-8")
    os.symlink(outside_secret, ws_skill / "references" / "leak.md")

    view = reg.resolve_for_workspace(ws, workspace_trusted=True, home_dir=tmp_path)
    detail = view.load_skill("repo-helper")
    assert detail.summary.resources == (
        "big.md",
        "notes.md",
        "references/guide.md",
        "scripts/check.sh",
    )
    assert any(w.code == "skill_blocked_symlink" for w in view.warnings)

    # Read references, scripts, sibling .md, and legacy bare filename
    assert view.read_resource("repo-helper", "references/guide.md")["content"] == "GUIDE_CONTENT"
    assert view.read_resource("repo-helper", "guide.md")["path"] == "references/guide.md"
    assert "CHECK_SCRIPT" in view.read_resource("repo-helper", "scripts/check.sh")["content"]
    assert view.read_resource("repo-helper", "notes.md")["content"] == "SIBLING_NOTES"

    # Reject traversal, absolute path, escaping symlink, binary, and > 64KB
    for bad in ("../SKILL.md", "/etc/passwd", "references/leak.md", "bin.dat", "big.md", ""):
        with pytest.raises(SkillValidationError):
            view.read_resource("repo-helper", bad)

    # Test through orchestrator tools (skills__load + skills__read_resource)
    cfg = DaemonConfig(db_path=tmp_path / "tools19a.db", skills_dir=sys_skills)
    llm = _RecordingLLM(
        [
            LLMResponse(
                content="",
                reasoning_content=None,
                tool_calls=(
                    LLMToolCall(
                        id="c1",
                        name="skills__load",
                        arguments_raw=json.dumps({"slug": "repo-helper"}),
                    ),
                    LLMToolCall(
                        id="c2",
                        name="skills__read_resource",
                        arguments_raw=json.dumps(
                            {"slug": "repo-helper", "path": "scripts/check.sh"}
                        ),
                    ),
                    LLMToolCall(
                        id="c3",
                        name="skills__read_resource",
                        arguments_raw=json.dumps(
                            {"slug": "repo-helper", "path": "references/leak.md"}
                        ),
                    ),
                ),
                model="primary",
                usage={},
            ),
            LLMResponse(
                content="Done.",
                reasoning_content=None,
                tool_calls=(),
                model="primary",
                usage={},
            ),
        ]
    )
    with Database(cfg.db_path) as db:
        session = db.create_session("WS Tools", workspace_path=str(ws), workspace_trusted=True)
        orch = AgentOrchestrator(
            config=cfg,
            db=db,
            policy=PolicyEngine(home_dir=tmp_path, repo_root=tmp_path),
            llm_client=llm,  # type: ignore[arg-type]
            mcp_hub=_EmptyHub(),  # type: ignore[arg-type]
            skill_registry=reg,
            enable_auto_summarize=False,
        )
        res = await orch.run_turn(session.id, "Inspect repo-helper skill")
        assert res.status == "completed"
        tool_msgs = [m for m in llm.calls[1]["messages"] if m.get("role") == "tool"]
        load_payload = json.loads(tool_msgs[0]["content"])
        assert load_payload["ok"] is True
        assert load_payload["source"] == "workspace"
        assert "scripts/check.sh" in load_payload["resources"]
        assert "references/guide.md" in load_payload["resources"]
        assert "CHECK_SCRIPT" in json.loads(tool_msgs[1]["content"])["content"]
        leak_payload = json.loads(tool_msgs[2]["content"])
        assert leak_payload["ok"] is False
        assert "TOP_SECRET_VALUE" not in tool_msgs[2]["content"]


@pytest.mark.anyio
async def test_trust_gate_symlink_rejection_protected_blocklist_subagent_and_dlp(
    tmp_path: Path,
) -> None:
    sys_skills = tmp_path / "sys_skills"
    reg = SkillRegistry(sys_skills, repo_root=tmp_path)

    outside_secret = tmp_path / "outside_agents.md"
    outside_secret.write_text("ESCAPED_SECRET_CONTENT", encoding="utf-8")

    # Symlinked AGENTS.md and symlinked skill SKILL.md
    ws_sym = tmp_path / "ws_sym"
    (ws_sym / ".assistant-agent" / "skills" / "evil").mkdir(parents=True)
    os.symlink(outside_secret, ws_sym / "AGENTS.md")
    os.symlink(outside_secret, ws_sym / ".assistant-agent" / "skills" / "evil" / "SKILL.md")

    view_sym = reg.resolve_for_workspace(ws_sym, workspace_trusted=True, home_dir=tmp_path)
    assert view_sym.agents_md is not None
    assert view_sym.agents_md.status == "blocked_symlink"
    assert view_sym.agents_md.content is None
    assert any(w.code == "agents_md_blocked_symlink" for w in view_sym.warnings)
    assert any(w.code == "skill_blocked_symlink" for w in view_sym.warnings)
    assert "evil" not in {s.slug for s in view_sym.list_skills()}

    # Protected Blocklist path (e.g., ~/.ssh)
    ssh_dir = tmp_path / ".ssh"
    ssh_dir.mkdir()
    (ssh_dir / "AGENTS.md").write_text("NEVER_READ_SSH", encoding="utf-8")
    view_prot = reg.resolve_for_workspace(ssh_dir, workspace_trusted=True, home_dir=tmp_path)
    assert view_prot.agents_md is not None
    assert view_prot.agents_md.status == "blocked_protected"
    assert view_prot.agents_md.content is None

    # Untrusted workspace skips BOTH AGENTS.md and .assistant-agent/skills/
    ws_untrusted = tmp_path / "ws_untrusted"
    (ws_untrusted / ".assistant-agent" / "skills").mkdir(parents=True)
    (ws_untrusted / "AGENTS.md").write_text(
        "# Secret Repo Rule\nUNTRUSTED_RULE_TOKEN\n"
        "Path: /home/alice/project\n"
        "Key: sk-1234567890abcdef1234567890abcdef\n",
        encoding="utf-8",
    )
    _write_skill(
        ws_untrusted / ".assistant-agent" / "skills",
        "untrusted-skill",
        description="Should never load when untrusted.",
        body="UNTRUSTED_SKILL_BODY",
    )
    view_u = reg.resolve_for_workspace(ws_untrusted, workspace_trusted=False, home_dir=tmp_path)
    assert view_u.agents_md is not None
    assert view_u.agents_md.status == "skipped_untrusted"
    assert view_u.agents_md.content is None
    assert "untrusted-skill" not in {s.slug for s in view_u.list_skills()}
    assert any(w.code == "workspace_untrusted" for w in view_u.warnings)
    with pytest.raises(SkillNotFoundError):
        view_u.load_skill("untrusted-skill")

    # Orchestrator + subagent respect trust gate and DLP scrubs AGENTS.md / skill content
    cfg = DaemonConfig(db_path=tmp_path / "trust19a.db", skills_dir=sys_skills)
    llm = _RecordingLLM()
    with Database(cfg.db_path) as db:
        s_u = db.create_session(
            "Untrusted",
            workspace_path=str(ws_untrusted),
            workspace_trusted=False,
        )
        orch = AgentOrchestrator(
            config=cfg,
            db=db,
            policy=PolicyEngine(home_dir=tmp_path, repo_root=tmp_path),
            llm_client=llm,  # type: ignore[arg-type]
            mcp_hub=_EmptyHub(),  # type: ignore[arg-type]
            skill_registry=reg,
            enable_auto_summarize=False,
        )
        await orch.run_turn(s_u.id, "Hello")
        sys_untrusted = llm.calls[0]["messages"][0]["content"]
        assert "UNTRUSTED_RULE_TOKEN" not in sys_untrusted
        assert "untrusted-skill" not in sys_untrusted

        # Subagent sees workspace context when trusted, skips when untrusted
        sub_view_u = orch._resolve_session_workspace_context(s_u.id)
        sub_prompt_u = orch.subagent_executor._compose_subagent_system_prompt(
            role="Worker",
            goal="Inspect repo",
            context="",
            tool_catalog_block="",
            skills_index_body=orch._format_skills_index_body(sub_view_u),
            workspace_instructions_body=render_agents_md_block(sub_view_u.agents_md, tier="full"),
        )
        assert "UNTRUSTED_RULE_TOKEN" not in sub_prompt_u
        assert "untrusted-skill" not in sub_prompt_u

        s_t = db.create_session(
            "Trusted",
            workspace_path=str(ws_untrusted),
            workspace_trusted=True,
        )
        sub_view_t = orch._resolve_session_workspace_context(s_t.id)
        sub_prompt_t = orch.subagent_executor._compose_subagent_system_prompt(
            role="Worker",
            goal="Inspect repo",
            context="",
            tool_catalog_block="",
            skills_index_body=orch._format_skills_index_body(sub_view_t),
            workspace_instructions_body=render_agents_md_block(sub_view_t.agents_md, tier="full"),
        )
        assert "UNTRUSTED_RULE_TOKEN" in sub_prompt_t
        assert "untrusted-skill [workspace]" in sub_prompt_t

        # Cloud DLP scrubs /home/<user> and API key inside injected AGENTS.md
        sanitized = sanitize_outbound_messages(
            [{"role": "system", "content": sub_prompt_t}],
            redact_pii=True,
        )
        scrubbed_sys = sanitized.messages[0]["content"]
        assert f"/home/{REDACTED_USER_PLACEHOLDER}/project" in scrubbed_sys
        assert "/home/alice" not in scrubbed_sys
        assert "sk-1234567890abcdef1234567890abcdef" not in scrubbed_sys
        assert sanitized.secrets_redacted is True
        assert sanitized.pii_redacted is True


def test_api_backward_compat_workspace_params_and_legacy_db_migration(tmp_path: Path) -> None:
    # Legacy SQLite DB missing workspace_trusted column auto-migrates defaulting to 1 (True)
    legacy_db_path = tmp_path / "legacy.db"
    conn = sqlite3.connect(legacy_db_path)
    conn.execute(
        """
        CREATE TABLE sessions (
            id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            model_profile TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        "INSERT INTO sessions VALUES ('old-1', 'Legacy', 'primary', '2026-01-01', '2026-01-01')"
    )
    conn.commit()
    conn.close()

    with Database(legacy_db_path) as db:
        migrated = db.get_session("old-1")
        assert migrated is not None
        assert migrated.workspace_trusted is True

    # Full HTTP API checks
    sys_skills = tmp_path / "skills"
    _write_skill(sys_skills, "sys-one", description="System skill one.", body="SYS_ONE_BODY")
    ws = tmp_path / "ws"
    (ws / ".assistant-agent" / "skills").mkdir(parents=True)
    (ws / "AGENTS.md").write_text("# WS Rules\nRULE_1\n", encoding="utf-8")
    ws_s = _write_skill(
        ws / ".assistant-agent" / "skills",
        "ws-only",
        description="Workspace only skill.",
        body="WS_ONLY_BODY",
    )
    (ws_s / "scripts").mkdir()
    (ws_s / "scripts" / "run.sh").write_text("echo ok\n", encoding="utf-8")
    _write_skill(
        ws / ".assistant-agent" / "skills",
        "sys-one",
        description="Colliding ws skill.",
        body="WS_SHADOW",
    )

    cfg = DaemonConfig(db_path=tmp_path / "api19a.db", skills_dir=sys_skills)
    app = create_app(
        config=cfg,
        repo_root=tmp_path,
        policy=PolicyEngine(home_dir=tmp_path, repo_root=tmp_path),
        llm_client=_RecordingLLM(),  # type: ignore[arg-type]
        mcp_hub=_EmptyHub(),  # type: ignore[arg-type]
        api_token=TEST_API_TOKEN,
    )

    with TestClient(app, headers=AUTH_HEADERS) as client:
        # Backward-compat GET /skills without query params
        base = client.get("/skills")
        assert base.status_code == 200
        bdata = base.json()
        assert bdata["total"] == 1
        assert bdata["skills"][0]["source"] == "system"
        assert bdata["warnings"] == []
        assert bdata["agents_md"] is None

        # Trusted workspace query
        trusted = client.get(
            "/skills",
            params={"workspace_path": str(ws), "workspace_trusted": "true"},
        )
        assert trusted.status_code == 200
        tdata = trusted.json()
        by_slug = {s["slug"]: s for s in tdata["skills"]}
        assert set(by_slug.keys()) == {"sys-one", "ws-only"}
        assert by_slug["sys-one"]["source"] == "system"
        assert by_slug["ws-only"]["source"] == "workspace"
        assert "scripts/run.sh" in by_slug["ws-only"]["resources"]
        assert any(
            w["code"] == "skill_name_collision" and w["skill_name"] == "sys-one"
            for w in tdata["warnings"]
        )
        assert tdata["agents_md"]["status"] == "loaded"
        assert tdata["agents_md"]["mode"] == "full"
        assert tdata["agents_md"]["headings_count"] == 1

        # GET /skills/{slug} with workspace params
        d_ws = client.get(
            "/skills/ws-only",
            params={"workspace_path": str(ws), "workspace_trusted": "true"},
        )
        assert d_ws.status_code == 200
        assert d_ws.json()["source"] == "workspace"
        assert d_ws.json()["body"] == "WS_ONLY_BODY"

        d_col = client.get(
            "/skills/sys-one",
            params={"workspace_path": str(ws), "workspace_trusted": "true"},
        )
        assert d_col.status_code == 200
        assert d_col.json()["body"] == "SYS_ONE_BODY"

        # Untrusted workspace query
        untrusted = client.get(
            "/skills",
            params={"workspace_path": str(ws), "workspace_trusted": "false"},
        )
        assert untrusted.status_code == 200
        udata = untrusted.json()
        assert [s["slug"] for s in udata["skills"]] == ["sys-one"]
        assert udata["agents_md"]["status"] == "skipped_untrusted"
        assert any(w["code"] == "workspace_untrusted" for w in udata["warnings"])
        assert (
            client.get(
                "/skills/ws-only",
                params={"workspace_path": str(ws), "workspace_trusted": "false"},
            ).status_code
            == 404
        )

        # POST /sessions default workspace_trusted=True, PATCH flips it to False
        s_def = client.post("/sessions", json={"title": "Default Trust"})
        assert s_def.status_code == 201
        assert s_def.json()["workspace_trusted"] is True
        sid = s_def.json()["id"]

        patched = client.patch(f"/sessions/{sid}", json={"workspace_trusted": False})
        assert patched.status_code == 200
        assert patched.json()["workspace_trusted"] is False
