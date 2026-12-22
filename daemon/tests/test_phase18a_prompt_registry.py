"""Hermetic tests for Task 18A: PromptRegistry, tier/family rendering, KV split, Option B, API."""

from __future__ import annotations

import ast
import json
import logging
import re
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from assistant_agent.agent.compaction import compact_session
from assistant_agent.agent.orchestrator import AgentOrchestrator
from assistant_agent.agent.prompt_registry import PromptRegistry
from assistant_agent.agent.prompts import (
    PromptBlock,
    apply_tool_guidance_parallelism,
    render_prompt_blocks,
    resolve_prompt_target,
)
from assistant_agent.api import create_app
from assistant_agent.browser.policy import BrowserPolicyStore
from assistant_agent.browser.subagent import BrowserSubagent, BrowserSubagentRunState
from assistant_agent.cloud import CloudProviderRegistry, CloudRouter
from assistant_agent.config import DaemonConfig, ModelProfile, default_model_profiles
from assistant_agent.llm.client import LLMResponse, LLMToolCall
from assistant_agent.mcp import canonical_to_wire_name
from assistant_agent.mcp.hub import find_repo_root
from assistant_agent.memory import MemoryManager
from assistant_agent.policy import PolicyEngine
from assistant_agent.storage import Database
from assistant_agent.vision import VisionInspector

TEST_TOKEN = "task-18a-test-token"
AUTH_HEADERS = {"Authorization": f"Bearer {TEST_TOKEN}"}


def _collect_live_tool_names(repo_root: Path) -> set[str]:
    live: set[str] = set()

    # 1. Rust assistant-code MCP tools
    mcp_rs = (repo_root / "crates" / "assistant-code" / "src" / "mcp.rs").read_text(
        encoding="utf-8"
    )
    coding_tools = set(re.findall(r'name:\s*"([a-z0-9_]+)"', mcp_rs))
    coding_tools |= set(re.findall(r'"(code_[a-z0-9_]+)"', mcp_rs))
    for tool in coding_tools:
        live.add(f"coding__{tool}")

    # 2. All 7 Python MCP server.py files
    py_servers = {
        "fedora_sys": "mcp_servers/fedora_sys/src/mcp_fedora_sys/server.py",
        "dev_ops": "mcp_servers/dev_ops/src/mcp_dev_ops/server.py",
        "files_rag": "mcp_servers/files_rag/src/mcp_files_rag/server.py",
        "kde_wayland": "mcp_servers/kde_wayland/src/mcp_kde_wayland/server.py",
        "web_search": "mcp_servers/web_search/src/mcp_web_search/server.py",
        "github": "mcp_servers/github_mcp/server.py",
        "google": "mcp_servers/google_workspace/server.py",
    }
    for ns, rel in py_servers.items():
        src = (repo_root / rel).read_text(encoding="utf-8")
        tree = ast.parse(src)
        found: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for dec in node.decorator_list:
                    dec_src = ast.unparse(dec)
                    if "tool" in dec_src:
                        m = re.search(r'name=[\'"]([a-zA-Z0-9_]+)[\'"]', dec_src)
                        found.add(m.group(1) if m else node.name)
        for m in re.finditer(r'Tool\(\s*name=[\'"]([a-zA-Z0-9_]+)[\'"]', src):
            found.add(m.group(1))
        for tool in found:
            live.add(f"{ns}__{tool}")

    # 3. Daemon built-in tools
    for f in sorted((repo_root / "daemon" / "src" / "assistant_agent").rglob("*.py")):
        src = f.read_text(encoding="utf-8")
        for m in re.finditer(
            r'["\']((?:tools|skills|memory|data|cloud|vision|browser|subagent)__[a-z0-9_]+)["\']',
            src,
        ):
            live.add(m.group(1))
    return live


def _collect_browser_subagent_tools(repo_root: Path) -> set[str]:
    src = (repo_root / "daemon" / "src" / "assistant_agent" / "browser" / "subagent.py").read_text(
        encoding="utf-8"
    )
    return set(re.findall(r'"name":\s*"(browser_[a-z0-9_]+)"', src))


def test_all_27_prompts_contract_kv_purity_budget_and_live_tool_parity() -> None:
    repo_root = find_repo_root()
    prompts_dir = repo_root / "prompts"
    reg = PromptRegistry(prompts_dir, repo_root=repo_root)
    specs = reg.list_specs()

    # Exact 27 prompt files across the 4 groups
    assert len(specs) == 27
    by_group: dict[str, int] = {}
    for s in specs:
        by_group[s.group] = by_group.get(s.group, 0) + 1
        assert not s.source_path.startswith("fallback:"), f"Unexpected fallback for {s.key}"
    assert by_group == {"core": 4, "modes": 3, "workers": 8, "namespaces": 12}

    # Check tool parity, wrappers, placeholders, bare angle brackets, and KV purity
    live_tools = _collect_live_tool_names(repo_root)
    internal_browser_tools = _collect_browser_subagent_tools(repo_root)
    assert len(internal_browser_tools) == 14

    for spec in specs:
        for tier_name, body in (("full", spec.full), ("compact", spec.compact)):
            assert len(body) <= spec.max_length, f"{spec.key}[{tier_name}] exceeds max_length"
            first_line = body.splitlines()[0].strip() if body else ""
            assert not first_line.startswith("# "), f"{spec.key}[{tier_name}] has outer # Heading"
            assert not first_line.startswith(f"<{spec.key}"), (
                f"{spec.key}[{tier_name}] has outer <{spec.key}> wrapper"
            )
            double_vars = re.findall(r"\{\{[^}]+\}\}", body)
            if spec.key == "tool_guidance":
                assert double_vars == ["{{tool_call_parallelism_rule}}"]
            else:
                assert double_vars == [], f"{spec.key}[{tier_name}] stray vars: {double_vars}"

            no_code = re.sub(r"```.*?```", "", body, flags=re.S)
            no_code = re.sub(r"`[^`]+`", "", no_code)
            if spec.key == "tool_guidance":
                no_code = no_code.replace("{{tool_call_parallelism_rule}}", "")
            assert re.findall(r"\{[a-zA-Z_][a-zA-Z0-9_]*\}", no_code) == []
            assert re.findall(r"</?[a-zA-Z_][a-zA-Z0-9_ -]*>", no_code) == []

            for tr in re.findall(r"\b([a-z][a-z0-9_]*__[a-z][a-z0-9_]*)\b", body):
                assert tr in live_tools, f"{spec.key}[{tier_name}] references unknown tool {tr!r}"
            if spec.key == "browser_subagent":
                for btool in re.findall(r"\b(browser_[a-z0-9_]+)\b", body):
                    if btool == "browser_subagent":
                        continue
                    assert btool in internal_browser_tools, (
                        f"browser_subagent[{tier_name}] unknown internal tool {btool!r}"
                    )

            # KV-cache purity for core prompts
            if spec.group == "core":
                for volatile in (
                    "workspace_path",
                    "session_id",
                    "reasoning_effort",
                    "2026-",
                    "model_name",
                ):
                    assert volatile not in body, (
                        f"core/{spec.key} contains volatile token {volatile!r}"
                    )

    # Compact core token budget well under 900 tokens (hard cap 1,400)
    compact_core = (
        reg.get("persona").compact
        + reg.get("tool_guidance").compact
        + reg.get("security_guardrails").compact
    )  # type: ignore[union-attr]
    est_tokens = len(compact_core) / 4
    assert est_tokens < 900, f"Compact core budget too high: {est_tokens:.1f} tokens"


def test_prompt_registry_hot_reload_fallback_and_silent_unknown_namespace(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    pdir = tmp_path / "prompts"
    (pdir / "core").mkdir(parents=True)
    (pdir / "namespaces").mkdir(parents=True)
    persona = pdir / "core" / "persona.md"
    persona.write_text(
        "---\n"
        "key: persona\n"
        "group: core\n"
        "title: Persona\n"
        "description: Test persona.\n"
        "warn_on_edit: false\n"
        "max_length: 1000\n"
        "---\n"
        "<!-- tier:full -->\n"
        "Initial full persona.\n"
        "<!-- tier:compact -->\n"
        "Initial compact persona.\n",
        encoding="utf-8",
    )
    reg = PromptRegistry(pdir)
    assert reg.get("persona").full == "Initial full persona."  # type: ignore[union-attr]
    assert reg.get("persona").compact == "Initial compact persona."  # type: ignore[union-attr]

    # Hot-reload on edit (change mtime_ns/size)
    persona.write_text(
        "---\n"
        "key: persona\n"
        "group: core\n"
        "title: Persona\n"
        "description: Test persona.\n"
        "warn_on_edit: false\n"
        "max_length: 1000\n"
        "---\n"
        "<!-- tier:full -->\n"
        "Updated full persona v2.\n",
        encoding="utf-8",
    )
    spec_v2 = reg.get("persona")
    assert spec_v2 is not None
    assert spec_v2.full == "Updated full persona v2."
    # Omitting compact falls back cleanly to full
    assert spec_v2.compact == "Updated full persona v2."

    # Corrupt file triggers fallback cleanly without crashing
    persona.write_text("not valid frontmatter", encoding="utf-8")
    with caplog.at_level(logging.WARNING):
        fb = reg.get("persona")
    assert fb is not None
    assert fb.source_path == "fallback:persona"
    assert any("Failed to load prompt" in r.message for r in caplog.records)

    # Unknown custom third-party MCP namespace returns None SILENTLY (zero warning spam)
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        assert reg.get_namespace("custom_third_party_mcp") is None
        assert reg.get("namespace_custom_third_party_mcp") is None
    assert caplog.records == []


def test_family_rendering_target_resolution_and_parallelism_gating() -> None:
    profiles = default_model_profiles()
    assert profiles["fast"].prompt_tier == "compact"
    assert profiles["fast"].prompt_family == "flat"
    assert profiles["vision"].prompt_tier == "compact"
    assert profiles["vision"].prompt_family == "flat"
    assert profiles["primary"].prompt_tier == "full"
    assert profiles["primary"].prompt_family == "markdown"
    assert profiles["primary_deep"].prompt_tier == "full"
    assert profiles["primary_deep"].prompt_family == "markdown"

    # Claude routed via OpenRouter -> xml / full
    claude_target = resolve_prompt_target(
        "cloud:openrouter:anthropic/claude-3.7-sonnet",
        profiles,
        type("_Prov", (), {"adapter": "openai_compat"})(),
    )
    assert claude_target.tier == "full"
    assert claude_target.family == "xml"

    # Anthropic adapter -> xml / full
    anth_target = resolve_prompt_target(
        "cloud:anthropic:claude-sonnet-4",
        profiles,
        type("_Prov", (), {"adapter": "anthropic"})(),
    )
    assert anth_target.tier == "full"
    assert anth_target.family == "xml"

    # Other OpenAI-compat cloud & @web_llm -> markdown / full
    nim_target = resolve_prompt_target(
        "cloud:nvidia_nim:nemotron-3-nano",
        profiles,
        type("_Prov", (), {"adapter": "openai_compat"})(),
    )
    assert nim_target.tier == "full"
    assert nim_target.family == "markdown"
    assert resolve_prompt_target("@web_llm", profiles).family == "markdown"

    # Family framing adapters
    blocks = [PromptBlock(key="persona", title="Persona & Style", body="Be concise.")]
    assert render_prompt_blocks(blocks, "xml") == "<persona>\nBe concise.\n</persona>"
    assert render_prompt_blocks(blocks, "markdown") == "## Persona & Style\nBe concise."
    assert render_prompt_blocks(blocks, "flat") == "Persona & Style:\nBe concise."

    # Parallelism gating + missing-placeholder append fallback
    no_par_full = apply_tool_guidance_parallelism(
        "Rules:\n- {{tool_call_parallelism_rule}}",
        tier="full",
        supports_parallel_tool_calls=False,
    )
    assert "at most one tool call per turn" in no_par_full
    assert "in parallel" not in no_par_full

    no_par_compact = apply_tool_guidance_parallelism(
        "User removed placeholder completely.",
        tier="compact",
        supports_parallel_tool_calls=False,
    )
    assert no_par_compact.endswith("- Call only ONE tool per turn.")

    par_compact = apply_tool_guidance_parallelism(
        "- {{tool_call_parallelism_rule}}",
        tier="compact",
        supports_parallel_tool_calls=True,
    )
    assert "Call independent read tools in parallel" in par_compact


class _MultiNsStubHub:
    def __init__(self, workspace: Path | None = None) -> None:
        self.workspace = workspace
        self.code_edit_calls: list[dict[str, Any]] = []
        self.code_read_calls: list[dict[str, Any]] = []

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    def list_connected_servers(self) -> dict[str, int]:
        return {"coding": 2, "github": 1, "google": 1, "web_search": 1, "fedora_sys": 1}

    def list_openai_tools(
        self,
        allowed_canonical_names: set[str] | None = None,
    ) -> list[dict[str, Any]]:
        tools = [
            {
                "type": "function",
                "function": {
                    "name": canonical_to_wire_name("coding.code_read"),
                    "description": "Read a file.",
                    "parameters": {
                        "type": "object",
                        "properties": {"path": {"type": "string"}},
                        "required": ["path"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": canonical_to_wire_name("coding.code_edit"),
                    "description": "Edit a file.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "path": {"type": "string"},
                            "old_text": {"type": "string"},
                            "new_text": {"type": "string"},
                        },
                        "required": ["path", "old_text", "new_text"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": canonical_to_wire_name("github.list_repos"),
                    "description": "List GitHub repos.",
                    "parameters": {"type": "object", "properties": {}},
                },
            },
            {
                "type": "function",
                "function": {
                    "name": canonical_to_wire_name("google.list_accounts"),
                    "description": "List Google accounts.",
                    "parameters": {"type": "object", "properties": {}},
                },
            },
            {
                "type": "function",
                "function": {
                    "name": canonical_to_wire_name("web_search.web_search"),
                    "description": "Search web.",
                    "parameters": {
                        "type": "object",
                        "properties": {"query": {"type": "string"}},
                        "required": ["query"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": canonical_to_wire_name("fedora_sys.get_current_time"),
                    "description": "Get local time.",
                    "parameters": {"type": "object", "properties": {}},
                },
            },
        ]
        if allowed_canonical_names is None:
            return tools
        return [
            t
            for t in tools
            if t["function"]["name"].replace("__", ".", 1) in allowed_canonical_names
        ]

    async def call_tool(self, canonical_name: str, arguments: dict[str, Any]) -> str:
        if canonical_name == "coding.code_read":
            self.code_read_calls.append(dict(arguments))
            raw = str(arguments.get("path") or "")
            p = Path(raw) if Path(raw).is_absolute() else (self.workspace or Path(".")) / raw
            p = p.resolve(strict=False)
            return json.dumps({"ok": True, "path": str(p), "content": p.read_text("utf-8")})
        if canonical_name == "coding.code_edit":
            self.code_edit_calls.append(dict(arguments))
            raw = str(arguments.get("path") or "")
            p = Path(raw) if Path(raw).is_absolute() else (self.workspace or Path(".")) / raw
            p = p.resolve(strict=False)
            return json.dumps(
                {"ok": True, "path": str(p), "diff": "---\n+++", "sha256_after": "abc"}
            )
        return json.dumps({"ok": True})


class _ScriptedLLM:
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
        max_tokens: int = 2048,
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
        if not self._responses:
            return LLMResponse(
                content="Done.",
                reasoning_content=None,
                tool_calls=(),
                model=profile.model,
                usage={},
            )
        return self._responses.pop(0)

    async def vision_completion(
        self,
        *,
        prompt: str,
        image_data_uri: str,
        profile: ModelProfile | None = None,
        max_tokens: int = 512,
    ) -> dict[str, Any]:
        return {"content": f"PROMPT_SEEN:{prompt}", "model": "vision", "usage": {}}


@pytest.mark.anyio
async def test_kv_cache_static_prefix_and_dynamic_runtime_context(tmp_path: Path) -> None:
    cfg = DaemonConfig(db_path=tmp_path / "kv.db")
    llm = _ScriptedLLM(
        [
            LLMResponse(
                content="T1", reasoning_content=None, tool_calls=(), model="primary", usage={}
            ),
            LLMResponse(
                content="T2", reasoning_content=None, tool_calls=(), model="primary", usage={}
            ),
            LLMResponse(
                content="T3", reasoning_content=None, tool_calls=(), model="primary", usage={}
            ),
            LLMResponse(
                content="Deep", reasoning_content=None, tool_calls=(), model="primary", usage={}
            ),
        ]
    )
    hub = _MultiNsStubHub(workspace=tmp_path)
    with Database(cfg.db_path) as db:
        db.update_user_profile(auto_episodic_summary=False)
        orch = AgentOrchestrator(
            config=cfg,
            db=db,
            policy=PolicyEngine(home_dir=tmp_path, repo_root=tmp_path),
            llm_client=llm,  # type: ignore[arg-type]
            mcp_hub=hub,  # type: ignore[arg-type]
            enable_auto_summarize=False,
        )
        s = db.create_session(
            "KV Test",
            model_profile="primary",
            coding_mode="plan",
            workspace_path=str(tmp_path),
        )
        await orch.run_turn(s.id, "Turn 1")
        await orch.run_turn(s.id, "Turn 2")
        await orch.run_turn(s.id, "Turn 3", reasoning_effort="high")
        await orch.run_turn(s.id, "Turn 4", model_profile="primary_deep")

        primary_static = orch.compose_static_core_prompt(model_id="primary")
        deep_static = orch.compose_static_core_prompt(model_id="primary_deep")
        assert primary_static == deep_static
        # Workspace path must NEVER appear in the static core
        assert str(tmp_path) not in primary_static

        for call in llm.calls:
            sys_msg = call["messages"][0]["content"]
            assert sys_msg.startswith(primary_static)
            # Dynamic suffix contains plan mode & runtime context
            assert "## Plan Mode" in sys_msg
            assert "## Runtime Context" in sys_msg
            assert f"workspace_path: {tmp_path}" in sys_msg
            assert "coding_mode: plan" in sys_msg
            assert "permission_mode:" in sys_msg
            assert "sandbox_network:" in sys_msg
            assert (
                "## Reference Skills (Optional Guides)" not in sys_msg
                or "not executable tools" in sys_msg
            )


@pytest.mark.anyio
async def test_option_b_compact_lru_namespace_cap_and_pin_overflow(tmp_path: Path) -> None:
    cfg = DaemonConfig(db_path=tmp_path / "lru.db")
    llm = _ScriptedLLM([])
    hub = _MultiNsStubHub(workspace=tmp_path)
    with Database(cfg.db_path) as db:
        orch = AgentOrchestrator(
            config=cfg,
            db=db,
            policy=PolicyEngine(home_dir=tmp_path, repo_root=tmp_path),
            llm_client=llm,  # type: ignore[arg-type]
            mcp_hub=hub,  # type: ignore[arg-type]
            enable_auto_summarize=False,
        )
        _, by_ns = orch._discover_catalog_tools(allow_subagent_delegate=False)

        # Case 1: 3 non-pinned external namespaces on compact tier -> evicts LRU (google)
        active = {"memory", "skills"}
        mru: list[str] = []
        r1 = json.loads(
            orch._execute_tools_activate(
                {"servers": ["google", "github"]},
                active_namespaces=active,
                by_namespace=by_ns,
                active_ns_mru=mru,
                prompt_tier="compact",
                pinned_namespaces=(),
            )
        )
        assert r1["ok"] is True
        assert {"google", "github"}.issubset(active)

        r2 = json.loads(
            orch._execute_tools_activate(
                {"servers": ["web_search"]},
                active_namespaces=active,
                by_namespace=by_ns,
                active_ns_mru=mru,
                prompt_tier="compact",
                pinned_namespaces=(),
            )
        )
        assert r2["evicted"] == ["google"]
        assert "google" not in active
        assert {"github", "web_search"}.issubset(active)

        # Re-activating evicted google succeeds cleanly and evicts LRU (github)
        r3 = json.loads(
            orch._execute_tools_activate(
                {"servers": ["google"]},
                active_namespaces=active,
                by_namespace=by_ns,
                active_ns_mru=mru,
                prompt_tier="compact",
                pinned_namespaces=(),
            )
        )
        assert r3["evicted"] == ["github"]
        assert "google" in active and "web_search" in active

        # Case 2: Pin-overflow (coding in IDE/Code mode + @github + @web_search)
        s_ide = db.create_session(
            "IDE Session",
            model_profile="fast",
            coding_mode="code",
            client_source="ide",
            workspace_path=str(tmp_path),
        )
        active2 = {"memory", "skills", "coding", "github", "web_search"}
        mru2 = ["coding", "github", "web_search"]
        r4 = json.loads(
            orch._execute_tools_activate(
                {"servers": ["fedora_sys"]},
                active_namespaces=active2,
                by_namespace=by_ns,
                session_id=s_ide.id,
                active_ns_mru=mru2,
                prompt_tier="compact",
                pinned_namespaces={"github", "web_search"},
            )
        )
        # Effective cap = max(2, 3 pinned) = 3; non-pinned fedora_sys must NOT evict pinned
        assert r4.get("evicted", []) == []
        assert {"coding", "github", "web_search"}.issubset(active2)


@pytest.mark.anyio
async def test_option_b_global_read_before_edit_and_subagent_isolation(tmp_path: Path) -> None:
    target_file = tmp_path / "src" / "app.tsx"
    target_file.parent.mkdir(parents=True)
    target_file.write_text("export const x = 1;\n", encoding="utf-8")

    cfg = DaemonConfig(db_path=tmp_path / "rbe.db")
    hub = _MultiNsStubHub(workspace=tmp_path)
    llm = _ScriptedLLM(
        [
            # 1. Edit unread existing file -> short-circuited
            LLMResponse(
                content="",
                reasoning_content=None,
                tool_calls=(
                    LLMToolCall(
                        id="e1",
                        name="coding__code_edit",
                        arguments_raw=json.dumps(
                            {"path": "src/app.tsx", "old_text": "1", "new_text": "2"}
                        ),
                    ),
                ),
                model="primary",
                usage={},
            ),
            # 2. Read using ./src/app.tsx (different relative spelling)
            LLMResponse(
                content="",
                reasoning_content=None,
                tool_calls=(
                    LLMToolCall(
                        id="r1",
                        name="coding__code_read",
                        arguments_raw=json.dumps({"path": "./src/app.tsx"}),
                    ),
                ),
                model="primary",
                usage={},
            ),
            # 3. Retry edit using src/app.tsx -> unlocked!
            LLMResponse(
                content="",
                reasoning_content=None,
                tool_calls=(
                    LLMToolCall(
                        id="e2",
                        name="coding__code_edit",
                        arguments_raw=json.dumps(
                            {"path": "src/app.tsx", "old_text": "1", "new_text": "2"}
                        ),
                    ),
                ),
                model="primary",
                usage={},
            ),
            LLMResponse(
                content="Edited.", reasoning_content=None, tool_calls=(), model="primary", usage={}
            ),
        ]
    )
    with Database(cfg.db_path) as db:
        db.update_user_profile(auto_episodic_summary=False)
        orch = AgentOrchestrator(
            config=cfg,
            db=db,
            policy=PolicyEngine(home_dir=tmp_path, repo_root=tmp_path),
            llm_client=llm,  # type: ignore[arg-type]
            mcp_hub=hub,  # type: ignore[arg-type]
            enable_auto_summarize=False,
        )
        orch.coding_policy_store.add_allowed_directory(str(tmp_path))
        s = db.create_session(
            "RBE Session",
            model_profile="primary",
            coding_mode="code",
            workspace_path=str(tmp_path),
        )
        res = await orch.run_turn(s.id, "Update app.tsx", connectors=["coding"])
        assert res.status == "completed"
        # First code_edit must NOT have invoked assistant-code or recorded a policy denial
        assert len(hub.code_edit_calls) == 1
        assert len(hub.code_read_calls) == 1
        tool_msgs = [m for m in db.get_messages(s.id) if m.role == "tool"]
        first_edit_payload = json.loads(tool_msgs[0].content)
        assert first_edit_payload["ok"] is False
        assert first_edit_payload["error"] == "read_before_edit_required"
        audit_rows = db.list_audit_events(session_id=s.id)
        assert not any(
            r.decision == "deny" and r.tool_name == "coding.code_edit" for r in audit_rows
        )

        # Subagent has isolated read_files set (does NOT inherit coordinator reads)
        isolated_set: set[str] = set()
        assert (
            orch.check_read_before_edit(
                "src/app.tsx", session_id=s.id, read_files_override=isolated_set
            )
            is not None
        )
        # Clear single path (simulating revert) revokes coordinator read state
        orch.clear_read_files(None, paths=[str(target_file.resolve())])
        assert orch.check_read_before_edit("src/app.tsx", session_id=s.id) is not None


@pytest.mark.anyio
async def test_all_8_workers_load_from_registry_and_honor_db_overrides(tmp_path: Path) -> None:
    cfg = DaemonConfig(db_path=tmp_path / "workers.db")
    reg = PromptRegistry(find_repo_root() / "prompts")
    llm = _ScriptedLLM(
        [
            LLMResponse(
                content="Session summary saved cleanly.",
                reasoning_content=None,
                tool_calls=(),
                model="fast",
                usage={},
            )
        ]
    )
    with Database(cfg.db_path) as db:
        db.update_prompt_sections(
            {
                "memory_summarizer": "CUSTOM_SUMMARIZER_RULE",
                "vision_inspector": "CUSTOM_VISION_PROMPT",
            },
            tier="compact",
            registry=reg,
        )
        db.update_prompt_sections(
            {"compaction": "CUSTOM_COMPACTION_RULE", "browser_subagent": "CUSTOM_BROWSER_RULE"},
            tier="full",
            registry=reg,
        )

        # 1. memory_summarizer (fast -> compact)
        s = db.create_session("Sum Test")
        db.add_message(s.id, "user", "Hello world")
        db.add_message(s.id, "assistant", "Hi there")
        mm = MemoryManager(db=db, llm_client=llm, config=cfg, prompt_registry=reg)
        await mm.summarize_session(s.id)
        assert llm.calls[-1]["messages"][0]["content"] == "CUSTOM_SUMMARIZER_RULE"

        # 2. vision_inspector (vision -> compact)
        vi = VisionInspector(llm_client=llm, config=cfg, prompt_registry=reg, db=db)  # type: ignore[arg-type]
        assert vi.default_prompt() == "CUSTOM_VISION_PROMPT"

        # 3. compaction (primary -> full)
        s2 = db.create_session("Comp Test")
        for i in range(6):
            db.add_message(s2.id, "user", f"u{i}")
            db.add_message(s2.id, "assistant", f"a{i}")
        llm._responses.append(
            LLMResponse(
                content="## Goal & Decisions\nok",
                reasoning_content=None,
                tool_calls=(),
                model="primary",
                usage={},
            )
        )
        await compact_session(
            db=db,
            llm_client=llm,
            session=s2,
            active_profile=cfg.get_profile("primary"),
            profile_name="primary",
            keep_recent_turns=1,
            prompt_registry=reg,
        )
        assert llm.calls[-1]["messages"][0]["content"] == "CUSTOM_COMPACTION_RULE"

        # 4. browser_subagent (primary -> full)
        bs = BrowserSubagent(
            llm_client=llm,  # type: ignore[arg-type]
            browser_client=None,  # type: ignore[arg-type]
            policy_store=BrowserPolicyStore(tmp_path / "bp.json"),
            default_profile=cfg.get_profile("primary"),
            prompt_registry=reg,
            db=db,
        )
        bmsgs = bs.build_messages(
            BrowserSubagentRunState(
                run_id="r1",
                task="Check site",
                session_id="s-browser",
                profile=cfg.get_profile("primary"),
                reasoning_effort=None,
                step_limit=25,
                max_identical_failures=2,
                snapshot_window=2,
            )
        )
        assert bmsgs[0]["content"] == "CUSTOM_BROWSER_RULE"

        # 5. cloud_consultant (worker loaded from registry)
        cr = CloudRouter(
            registry=CloudProviderRegistry(tmp_path / "cp.json"),
            db=db,
            prompt_registry=reg,
            enable_background_probes=False,
        )
        assert cr.prompt_registry is reg

        # 6-8. orchestrator_coordinator, subagent_worker, commit_message present on disk
        for wk in ("orchestrator_coordinator", "subagent_worker", "commit_message"):
            spec = reg.get(wk)
            assert spec is not None and not spec.source_path.startswith("fallback:")


def test_tier_aware_db_legacy_migration_and_prompt_api(tmp_path: Path) -> None:
    cfg = DaemonConfig(db_path=tmp_path / "api.db")
    # Seed legacy flat string override directly into DB before starting app
    with Database(cfg.db_path) as db:
        db._set_setting_json("prompt_sections", {"custom_instructions": "Legacy flat note."})
        assert db.get_prompt_sections(tier="full")["custom_instructions"] == "Legacy flat note."

    app = create_app(
        config=cfg,
        llm_client=_ScriptedLLM([]),  # type: ignore[arg-type]
        mcp_hub=_MultiNsStubHub(workspace=tmp_path),  # type: ignore[arg-type]
        policy=PolicyEngine(home_dir=tmp_path, repo_root=tmp_path),
        api_token=TEST_TOKEN,
    )
    with TestClient(app, headers=AUTH_HEADERS) as client:
        resp = client.get("/settings/prompts")
        assert resp.status_code == 200
        data = resp.json()
        assert data["total"] == 27
        assert set(data["groups"].keys()) == {"core", "modes", "workers", "namespaces"}
        assert len(data["groups"]["core"]) == 4
        assert len(data["groups"]["modes"]) == 3
        assert len(data["groups"]["workers"]) == 8
        assert len(data["groups"]["namespaces"]) == 12
        by_key = {s["key"]: s for s in data["sections"]}
        assert by_key["custom_instructions"]["full_content"] == "Legacy flat note."
        assert by_key["custom_instructions"]["content"] == "Legacy flat note."
        assert by_key["custom_instructions"]["is_overridden_full"] is True
        assert by_key["custom_instructions"]["is_overridden_compact"] is False

        # Tier-aware PUT on compact tier does not clobber full tier
        put_c = client.put(
            "/settings/prompts",
            json={"tier": "compact", "updates": {"persona": "Compact custom persona."}},
        )
        assert put_c.status_code == 200
        by_key2 = {s["key"]: s for s in put_c.json()["sections"]}
        assert by_key2["persona"]["is_overridden_compact"] is True
        assert by_key2["persona"]["is_overridden_full"] is False
        assert by_key2["persona"]["compact_content"] == "Compact custom persona."

        # Preview endpoint renders distinct family framing
        prev_flat = client.get(
            "/settings/prompts/preview?tier=compact&family=flat&coding_mode=plan"
        )
        assert prev_flat.status_code == 200
        pf = prev_flat.json()
        assert "Persona & Style:\nCompact custom persona." in pf["static_core"]
        assert "Plan Mode:" in pf["dynamic_suffix"]

        prev_xml = client.get("/settings/prompts/preview?tier=full&family=xml&coding_mode=code")
        assert prev_xml.status_code == 200
        px = prev_xml.json()
        assert "<persona>" in px["static_core"]
        assert "</persona>" in px["static_core"]
        assert "<mode_code>" in px["dynamic_suffix"]

        # Reset compact tier only leaves full override intact
        rst = client.post(
            "/settings/prompts/reset",
            json={"section_key": "persona", "tier": "compact"},
        )
        assert rst.status_code == 200
        by_key3 = {s["key"]: s for s in rst.json()["sections"]}
        assert by_key3["persona"]["is_overridden_compact"] is False
        assert by_key3["custom_instructions"]["is_overridden_full"] is True
