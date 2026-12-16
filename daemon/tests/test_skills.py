"""Hermetic tests for SkillRegistry, tools, orchestrator injection, and /skills API."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from assistant_agent.agent import AgentOrchestrator
from assistant_agent.api import create_app
from assistant_agent.config import DaemonConfig, ModelProfile
from assistant_agent.llm import LLMResponse, LLMToolCall
from assistant_agent.policy import PolicyEngine
from assistant_agent.skills import (
    SkillAlreadyExistsError,
    SkillDisabledError,
    SkillNotFoundError,
    SkillRegistry,
    SkillValidationError,
    parse_skill_markdown,
    serialize_skill_markdown,
    validate_skill_slug,
)
from assistant_agent.storage import Database

TEST_API_TOKEN = "skills-test-token"
AUTH_HEADERS = {"Authorization": f"Bearer {TEST_API_TOKEN}"}


class RecordingSkillsLLM:
    def __init__(self, responses: list[LLMResponse]) -> None:
        self._responses = list(responses)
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
        if not self._responses:
            raise AssertionError("RecordingSkillsLLM ran out of responses")
        return self._responses.pop(0)


class EmptyHub:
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


def test_frontmatter_roundtrip_preserves_unknown_fields_and_tags() -> None:
    raw = """---
name: supabase-ops
description: Manage Supabase schemas and RLS policies safely.
tags:
  - postgres
  - supabase
enabled: true
argument_hint: "<table name>"
license: MIT
custom_vendor_key: keep-me
metadata:
  author: local-dev
---

# Supabase Ops

Always inspect RLS policies before migrations.
"""
    fm, body = parse_skill_markdown(raw)
    assert fm["name"] == "supabase-ops"
    assert fm["tags"] == ["postgres", "supabase"]
    assert fm["enabled"] is True
    assert fm["custom_vendor_key"] == "keep-me"
    assert fm["metadata"] == {"author": "local-dev"}
    assert "Always inspect RLS policies" in body

    serialized = serialize_skill_markdown(fm, body)
    fm2, body2 = parse_skill_markdown(serialized)
    assert fm2["custom_vendor_key"] == "keep-me"
    assert fm2["license"] == "MIT"
    assert fm2["tags"] == ["postgres", "supabase"]
    assert body2 == body


@pytest.mark.parametrize(
    "bad_slug",
    ["", "   ", "../etc", "a/b", "a--b", "Bad_Slug", "-leading", "trailing-", "a" * 65],
)
def test_validate_skill_slug_rejects_invalid_and_traversal(bad_slug: str) -> None:
    with pytest.raises(SkillValidationError):
        validate_skill_slug(bad_slug)


def test_registry_isolates_malformed_skill_and_hot_reloads_from_disk(tmp_path: Path) -> None:
    skills_dir = tmp_path / "skills"
    reg = SkillRegistry(skills_dir, repo_root=tmp_path)

    # Create one valid skill and one malformed skill
    good = reg.create_skill(
        slug="fedora-ops",
        description="Fedora diagnostics.",
        body="# Fedora\nUse tier 0 tools first.",
        tags=["fedora"],
    )
    assert good.summary.slug == "fedora-ops"
    rev1 = reg.revision

    broken_dir = skills_dir / "broken-skill"
    broken_dir.mkdir(parents=True)
    (broken_dir / "SKILL.md").write_text("no frontmatter here", encoding="utf-8")

    # Listing hot-reloads, isolates broken-skill with parse_error, keeps fedora-ops healthy
    listed = reg.list_skills(include_disabled=True)
    by_slug = {s.slug: s for s in listed}
    assert set(by_slug.keys()) == {"fedora-ops", "broken-skill"}
    assert by_slug["fedora-ops"].parse_error is None
    assert by_slug["broken-skill"].parse_error is not None
    assert reg.revision > rev1

    # Drop a brand-new skill directly on disk (zero restart!)
    rev2 = reg.revision
    supa_dir = skills_dir / "supabase"
    (supa_dir / "references").mkdir(parents=True)
    (supa_dir / "SKILL.md").write_text(
        "---\nname: supabase\ndescription: Supabase Postgres workflow.\n"
        "enabled: true\n---\n\n# Supabase\nCheck RLS.\n",
        encoding="utf-8",
    )
    (supa_dir / "references" / "rls.md").write_text(
        "Enable RLS on all public tables.", encoding="utf-8"
    )

    enabled = reg.list_skills(include_disabled=False)
    assert [s.slug for s in enabled] == ["fedora-ops", "supabase"]
    assert reg.revision > rev2

    # Reference read works & traversal is blocked
    ref = reg.read_reference("supabase", "rls.md")
    assert ref["ok"] is True
    assert ref["path"] == "references/rls.md"
    assert "Enable RLS" in ref["content"]

    for bad_ref in ("../SKILL.md", "/etc/passwd", "sub/../../SKILL.md", ""):
        with pytest.raises(SkillValidationError):
            reg.read_reference("supabase", bad_ref)

    # Disabled skill cannot be loaded
    reg.update_skill("supabase", enabled=False)
    with pytest.raises(SkillDisabledError):
        reg.load_skill("supabase")

    # Duplicate creation raises 409-mapped error
    with pytest.raises(SkillAlreadyExistsError):
        reg.create_skill(slug="fedora-ops", description="dup", body="dup")

    # Unknown skill raises NotFound
    with pytest.raises(SkillNotFoundError):
        reg.get_skill("does-not-exist")


@pytest.mark.anyio
async def test_orchestrator_hot_reload_tools_and_active_skills_injection(tmp_path: Path) -> None:
    skills_dir = tmp_path / "skills"
    reg = SkillRegistry(skills_dir, repo_root=tmp_path)
    reg.create_skill(
        slug="fedora-ops",
        description="Fedora host diagnostics.",
        body="# Fedora Ops\nCheck journalctl first.",
    )
    (skills_dir / "fedora-ops" / "references").mkdir(parents=True)
    (skills_dir / "fedora-ops" / "references" / "cheatsheet.md").write_text(
        "Use journalctl --user -n 50.", encoding="utf-8"
    )

    cfg = DaemonConfig(db_path=tmp_path / "skills_orch.db", skills_dir=skills_dir)
    llm = RecordingSkillsLLM(
        [
            # Turn 1: calls skills__load and skills__read_resource
            LLMResponse(
                content="",
                reasoning_content=None,
                tool_calls=(
                    LLMToolCall(
                        id="s1",
                        name="skills__load",
                        arguments_raw='{"slug": "fedora-ops"}',
                    ),
                    LLMToolCall(
                        id="s2",
                        name="skills__read_resource",
                        arguments_raw='{"slug": "fedora-ops", "path": "cheatsheet.md"}',
                    ),
                ),
                model="primary",
                usage={},
            ),
            LLMResponse(
                content="Loaded fedora-ops and cheatsheet.",
                reasoning_content=None,
                tool_calls=(),
                model="primary",
                usage={},
            ),
            # Turn 2: after dropping a new skill on disk into the SAME existing session
            LLMResponse(
                content="Using newly dropped supabase skill.",
                reasoning_content=None,
                tool_calls=(),
                model="primary",
                usage={},
            ),
        ]
    )

    with Database(cfg.db_path) as db:
        session = db.create_session("Existing Chat")
        orch = AgentOrchestrator(
            config=cfg,
            db=db,
            policy=PolicyEngine(home_dir=tmp_path, repo_root=tmp_path),
            llm_client=llm,  # type: ignore[arg-type]
            mcp_hub=EmptyHub(),  # type: ignore[arg-type]
            skill_registry=reg,
            enable_auto_summarize=False,
        )

        t1 = await orch.run_turn(session.id, "Help with Fedora logs")
        assert t1.status == "completed"
        assert "- /fedora-ops: Fedora host diagnostics." in llm.calls[0]["messages"][0]["content"]
        advertised = {t["function"]["name"] for t in llm.calls[0]["tools"]}
        assert {"skills__load", "skills__read_resource"}.issubset(advertised)
        # Tool results from skills__load and skills__read_resource passed back to LLM
        tool_msgs = [m for m in llm.calls[1]["messages"] if m.get("role") == "tool"]
        assert any("Check journalctl first." in m["content"] for m in tool_msgs)
        assert any("journalctl --user -n 50." in m["content"] for m in tool_msgs)

        # Drop a new skill on disk mid-conversation with ZERO restart
        supa_dir = skills_dir / "supabase"
        supa_dir.mkdir(parents=True)
        (supa_dir / "SKILL.md").write_text(
            "---\nname: supabase\ndescription: Supabase migrations.\n"
            "enabled: true\n---\n\n# Supabase\nUse RLS.\n",
            encoding="utf-8",
        )

        t2 = await orch.run_turn(
            session.id,
            "Audit my tables",
            active_skills=["supabase"],
        )
        assert t2.status == "completed"
        sys_msg_t2 = llm.calls[2]["messages"][0]["content"]
        assert "- /supabase: Supabase migrations." in sys_msg_t2
        latest_user_t2 = llm.calls[2]["messages"][-1]["content"]
        assert "[Active Skill: /supabase]" in latest_user_t2
        assert "Use RLS." in latest_user_t2


def test_skills_http_crud_lifecycle_and_audit(tmp_path: Path) -> None:
    cfg = DaemonConfig(db_path=tmp_path / "skills_api.db", skills_dir=tmp_path / "skills")
    app = create_app(
        config=cfg,
        repo_root=tmp_path,
        policy=PolicyEngine(home_dir=tmp_path, repo_root=tmp_path),
        llm_client=RecordingSkillsLLM([]),  # type: ignore[arg-type]
        mcp_hub=EmptyHub(),  # type: ignore[arg-type]
        api_token=TEST_API_TOKEN,
    )

    with TestClient(app, headers=AUTH_HEADERS) as client:
        # Initially empty
        r0 = client.get("/skills")
        assert r0.status_code == 200
        assert r0.json()["total"] == 0

        # Invalid slug -> 422
        assert (
            client.post(
                "/skills",
                json={"slug": "Bad--Slug", "description": "bad", "body": "x"},
            ).status_code
            == 422
        )

        # Create -> 201
        created = client.post(
            "/skills",
            json={
                "slug": "frontend-design",
                "description": "Build crisp local React UIs.",
                "body": "# Frontend\nUse semantic HTML.",
                "tags": ["react", "ui"],
                "enabled": True,
                "argument_hint": "<component>",
            },
        )
        assert created.status_code == 201
        cdata = created.json()
        assert cdata["slug"] == "frontend-design"
        assert cdata["tags"] == ["react", "ui"]
        assert "Use semantic HTML." in cdata["body"]

        # Duplicate -> 409
        assert (
            client.post(
                "/skills",
                json={"slug": "frontend-design", "description": "dup", "body": "dup"},
            ).status_code
            == 409
        )

        # Get detail -> 200, missing -> 404, invalid -> 400
        assert client.get("/skills/frontend-design").status_code == 200
        assert client.get("/skills/missing-one").status_code == 404
        assert client.get("/skills/Bad_Slug").status_code == 400

        # Update -> 200
        updated = client.put(
            "/skills/frontend-design",
            json={"description": "Updated React UI skill.", "body": "# Updated\nKeep accessible."},
        )
        assert updated.status_code == 200
        assert updated.json()["description"] == "Updated React UI skill."

        # Toggle -> 200
        toggled = client.patch("/skills/frontend-design/toggle", json={"enabled": False})
        assert toggled.status_code == 200
        assert toggled.json()["enabled"] is False

        # Reload -> 200
        reloaded = client.post("/skills/reload")
        assert reloaded.status_code == 200
        assert reloaded.json()["total"] == 1
        assert reloaded.json()["enabled_count"] == 0

        # Delete -> 200
        deleted = client.delete("/skills/frontend-design")
        assert deleted.status_code == 200
        assert deleted.json() == {"deleted": True, "slug": "frontend-design"}
        assert client.get("/skills").json()["total"] == 0

        # Audit log recorded create, update, delete
        audits = client.get("/audit").json()
        assert {"skills.create", "skills.update", "skills.delete"}.issubset(
            {a["tool_name"] for a in audits}
        )
