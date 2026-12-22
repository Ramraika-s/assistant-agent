"""Hermetic FastAPI /cloud/* control plane, /models exposure, and cloud.consult/status tests."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from assistant_agent.api import create_app
from assistant_agent.config import DaemonConfig, ModelProfile
from assistant_agent.llm import LLMResponse, LLMToolCall
from assistant_agent.memory.dlp import clear_runtime_secrets
from assistant_agent.policy import PolicyDecision, PolicyEngine, PolicyTier

TEST_API_TOKEN = "test-cloud-api-token"
AUTH_HEADERS = {"Authorization": f"Bearer {TEST_API_TOKEN}"}


@pytest.fixture(autouse=True)
def _clean_dlp() -> Any:
    clear_runtime_secrets()
    yield
    clear_runtime_secrets()


class _ScriptedLocalLLM:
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
            raise AssertionError("No scripted local responses remaining")
        return self._responses.pop(0)


class _EmptyStubHub:
    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    def list_connected_servers(self) -> dict[str, int]:
        return {}

    def list_openai_tools(
        self, allowed_canonical_names: set[str] | None = None
    ) -> list[dict[str, Any]]:
        del allowed_canonical_names
        return []

    async def call_tool(self, canonical_name: str, arguments: dict[str, Any]) -> str:
        raise AssertionError(f"Unexpected MCP call {canonical_name}")


def test_policy_registers_cloud_tools_as_tier_0() -> None:
    engine = PolicyEngine()
    ev1 = engine.evaluate("cloud.consult", {"task": "Explain quicksort"})
    ev2 = engine.evaluate("cloud.status", {})
    assert ev1.tier is PolicyTier.TIER_0_READ_ONLY
    assert ev1.decision is PolicyDecision.AUTO_ALLOW
    assert ev2.tier is PolicyTier.TIER_0_READ_ONLY
    assert ev2.decision is PolicyDecision.AUTO_ALLOW


def test_cloud_control_plane_crud_patch_test_reset_budgets_and_models(tmp_path: Path) -> None:
    cfg = DaemonConfig(db_path=tmp_path / "runtime" / "daemon.db")

    probe_status = {"code": 404}

    def cloud_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        if probe_status["code"] != 200:
            return httpx.Response(probe_status["code"], json={"error": "model not found"})
        return httpx.Response(
            200,
            json={
                "model": body["model"],
                "choices": [{"message": {"role": "assistant", "content": "OK"}}],
                "usage": {"prompt_tokens": 4, "completion_tokens": 1, "total_tokens": 5},
            },
        )

    app = create_app(
        config=cfg,
        repo_root=tmp_path,
        policy=PolicyEngine(home_dir=tmp_path, repo_root=tmp_path),
        llm_client=_ScriptedLocalLLM([]),  # type: ignore[arg-type]
        mcp_hub=_EmptyStubHub(),  # type: ignore[arg-type]
        cloud_transport=httpx.MockTransport(cloud_handler),
        api_token=TEST_API_TOKEN,
    )

    with TestClient(app) as client:
        # Requires auth
        assert client.get("/cloud/overview").status_code == 401

        # Presets
        presets = client.get("/cloud/presets", headers=AUTH_HEADERS)
        assert presets.status_code == 200
        preset_ids = {p["id"] for p in presets.json()["presets"]}
        assert "nvidia_nim" in preset_ids
        assert "anthropic" in preset_ids

        # Initial overview
        ov0 = client.get("/cloud/overview", headers=AUTH_HEADERS)
        assert ov0.status_code == 200
        assert ov0.json()["budgets"]["daily_usd_cap"] == 2.00
        assert ov0.json()["budgets"]["daily_token_cap"] == 200_000

        # Create provider (key masked in response)
        raw_key = "nvapi-api-test-secret-1234567890"
        p_resp = client.post(
            "/cloud/providers",
            headers=AUTH_HEADERS,
            json={"preset": "nvidia_nim", "api_key": raw_key},
        )
        assert p_resp.status_code == 201
        pdata = p_resp.json()
        assert pdata["id"] == "nvidia_nim"
        assert pdata["api_key_set"] is True
        assert raw_key not in json.dumps(pdata)

        # Patch provider RPM toggle
        p_patch = client.patch(
            "/cloud/providers/nvidia_nim",
            headers=AUTH_HEADERS,
            json={"rpm_limit_enabled": False, "rpm_limit": 80, "redact_pii": False},
        )
        assert p_patch.status_code == 200
        assert p_patch.json()["rpm_limit_enabled"] is False
        assert p_patch.json()["rpm_limit"] == 80
        assert p_patch.json()["redact_pii"] is False

        # Create two models: one allow_in_chat=True, one allow_in_chat=False
        m1_resp = client.post(
            "/cloud/models",
            headers=AUTH_HEADERS,
            json={
                "provider_id": "nvidia_nim",
                "model_id": "old/deprecated-model",
                "display_name": "NIM Deprecated",
                "model_key": "nim_main",
                "pool": "free",
                "priority": 1,
                "allow_in_chat": True,
            },
        )
        assert m1_resp.status_code == 201
        slug = m1_resp.json()["id"]
        assert slug == "cloud:nvidia_nim:nim_main"

        m2_resp = client.post(
            "/cloud/models",
            headers=AUTH_HEADERS,
            json={
                "provider_id": "nvidia_nim",
                "model_id": "consult-only-model",
                "display_name": "Consult Only",
                "model_key": "consult_only",
                "allow_in_chat": False,
                "allow_in_consult": True,
            },
        )
        assert m2_resp.status_code == 201

        # GET /models exposes enabled allow_in_chat cloud model only
        models_list = client.get("/models", headers=AUTH_HEADERS).json()
        cloud_entries = {m["name"]: m for m in models_list if m["is_cloud"]}
        assert list(cloud_entries.keys()) == [slug]
        assert cloud_entries[slug]["provider_id"] == "nvidia_nim"
        assert cloud_entries[slug]["pool"] == "free"
        assert cloud_entries[slug]["resource_pool"] == "cloud:nvidia_nim"
        assert cloud_entries[slug]["health_status"] == "unverified"

        # Test probe failing with 404 -> marks model deprecated & removes from /models
        t_fail = client.post(f"/cloud/models/{slug}/test", headers=AUTH_HEADERS)
        assert t_fail.status_code == 200
        assert t_fail.json()["ok"] is False
        assert t_fail.json()["status_code"] == 404
        assert t_fail.json()["model"]["health_status"] == "deprecated"
        assert t_fail.json()["model"]["deprecated"] is True
        assert t_fail.json()["model"]["enabled"] is False
        models_after_404 = client.get("/models", headers=AUTH_HEADERS).json()
        assert all(m["name"] != slug for m in models_after_404)

        # Patch upstream model_id inline + reset -> clears deprecation, healthy + probe 200
        m_patch = client.patch(
            f"/cloud/models/{slug}",
            headers=AUTH_HEADERS,
            json={"model_id": "meta/llama-3.3-70b-instruct"},
        )
        assert m_patch.status_code == 200
        assert m_patch.json()["model_id"] == "meta/llama-3.3-70b-instruct"

        reset_resp = client.post(f"/cloud/models/{slug}/reset", headers=AUTH_HEADERS)
        assert reset_resp.status_code == 200
        assert reset_resp.json()["model"]["health_status"] == "healthy"
        assert reset_resp.json()["model"]["deprecated"] is False
        assert reset_resp.json()["model"]["enabled"] is True

        probe_status["code"] = 200
        t_ok = client.post(f"/cloud/models/{slug}/test", headers=AUTH_HEADERS)
        assert t_ok.status_code == 200
        assert t_ok.json()["ok"] is True
        assert t_ok.json()["model"]["health_status"] == "healthy"

        # Update budgets
        b_resp = client.patch(
            "/cloud/budgets",
            headers=AUTH_HEADERS,
            json={
                "daily_usd_cap": 3.50,
                "daily_token_cap": 350000,
                "auto_spillover_to_paid": False,
            },
        )
        assert b_resp.status_code == 200
        assert b_resp.json() == {
            "daily_usd_cap": 3.5,
            "daily_token_cap": 350000,
            "auto_spillover_to_paid": False,
        }

        # Usage endpoint shows the 2 probe runs
        usage_resp = client.get("/cloud/usage?days=7", headers=AUTH_HEADERS)
        assert usage_resp.status_code == 200
        assert len(usage_resp.json()["entries"]) == 2
        assert usage_resp.json()["entries"][0]["caller"] == "test"

        # Delete model and provider
        del_m = client.delete(f"/cloud/models/{slug}", headers=AUTH_HEADERS)
        assert del_m.json()["deleted"] is True
        del_prov = client.delete("/cloud/providers/nvidia_nim", headers=AUTH_HEADERS)
        assert del_prov.status_code == 200
        assert del_prov.json()["removed_models"] == ["cloud:nvidia_nim:consult_only"]


def test_orchestrator_cloud_consult_and_cloud_status_via_tools_activate(tmp_path: Path) -> None:
    cfg = DaemonConfig(db_path=tmp_path / "runtime" / "daemon.db")

    def cloud_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        return httpx.Response(
            200,
            json={
                "model": body["model"],
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": "Use a bounded sliding window deque.",
                        }
                    }
                ],
                "usage": {"prompt_tokens": 30, "completion_tokens": 12, "total_tokens": 42},
            },
        )

    local_llm = _ScriptedLocalLLM(
        [
            # Step 1: local model discovers and activates cloud toolset
            LLMResponse(
                content="",
                reasoning_content=None,
                tool_calls=(
                    LLMToolCall(
                        id="act_cloud",
                        name="tools__activate",
                        arguments_raw='{"servers": ["cloud"]}',
                    ),
                ),
                model="primary",
                usage={"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            ),
            # Step 2: local model calls cloud__status and cloud__consult
            LLMResponse(
                content="",
                reasoning_content=None,
                tool_calls=(
                    LLMToolCall(
                        id="st_1",
                        name="cloud__status",
                        arguments_raw="{}",
                    ),
                    LLMToolCall(
                        id="co_1",
                        name="cloud__consult",
                        arguments_raw=json.dumps(
                            {
                                "task": "How should I implement an RPM rate limiter?",
                                "context": "User email is dev@example.com in /home/shivam/repo",
                            }
                        ),
                    ),
                ),
                model="primary",
                usage={"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30},
            ),
            # Step 3: final response
            LLMResponse(
                content="Cloud recommended a bounded sliding window deque.",
                reasoning_content=None,
                tool_calls=(),
                model="primary",
                usage={"prompt_tokens": 25, "completion_tokens": 9, "total_tokens": 34},
            ),
        ]
    )

    app = create_app(
        config=cfg,
        repo_root=tmp_path,
        policy=PolicyEngine(home_dir=tmp_path, repo_root=tmp_path),
        llm_client=local_llm,  # type: ignore[arg-type]
        mcp_hub=_EmptyStubHub(),  # type: ignore[arg-type]
        cloud_transport=httpx.MockTransport(cloud_handler),
        api_token=TEST_API_TOKEN,
    )

    with TestClient(app) as client:
        # Configure a free cloud model via API
        client.post(
            "/cloud/providers",
            headers=AUTH_HEADERS,
            json={"preset": "nvidia_nim", "api_key": "nvapi-orch-key-1234567890"},
        )
        client.post(
            "/cloud/models",
            headers=AUTH_HEADERS,
            json={
                "provider_id": "nvidia_nim",
                "model_id": "qwen/qwen3-235b",
                "display_name": "Qwen 235B",
                "pool": "free",
            },
        )

        client.put("/profile", headers=AUTH_HEADERS, json={"auto_episodic_summary": False})
        s_resp = client.post("/sessions", headers=AUTH_HEADERS, json={"title": "Consult Flow"})
        sid = s_resp.json()["id"]

        chat = client.post(
            f"/sessions/{sid}/chat",
            headers=AUTH_HEADERS,
            json={"content": "Design an RPM limiter"},
        )
        assert chat.status_code == 200
        cdata = chat.json()
        assert cdata["status"] == "completed"
        assert "sliding window" in cdata["assistant_message"]["content"]

        # Step 1 system prompt included cloud in Available toolsets; step 2 included JIT micro-rule
        assert "- cloud (2): consult, status" in local_llm.calls[0]["messages"][0]["content"]
        assert "## Cloud Model Consult" in local_llm.calls[1]["messages"][0]["content"]

        # Audit log and cloud_usage_log both recorded the consult call with PII redaction
        usage = client.get("/cloud/usage", headers=AUTH_HEADERS).json()
        assert len(usage["entries"]) == 1
        entry = usage["entries"][0]
        assert entry["caller"] == "cloud.consult"
        assert entry["session_id"] == sid
        assert entry["pii_redacted"] is True
        assert entry["prompt_tokens"] == 30
        assert entry["completion_tokens"] == 12
        assert entry["key_id"] == "default"
        assert entry["key_label"] == "Primary Key"


def test_cloud_multi_key_crud_sync_settings_and_prune_endpoints(tmp_path: Path) -> None:
    cfg = DaemonConfig(db_path=tmp_path / "runtime" / "daemon.db")

    models_catalog = {
        "data": [
            {"id": "qwen/qwen3-coder-480b-a35b-instruct"},
            {"id": "nvidia/llama-3.1-nemotron-nano-8b-v1"},
        ]
    }

    def cloud_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json=models_catalog)
        return httpx.Response(404)

    app = create_app(
        config=cfg,
        repo_root=tmp_path,
        policy=PolicyEngine(home_dir=tmp_path, repo_root=tmp_path),
        llm_client=_ScriptedLocalLLM([]),  # type: ignore[arg-type]
        mcp_hub=_EmptyStubHub(),  # type: ignore[arg-type]
        cloud_transport=httpx.MockTransport(cloud_handler),
        api_token=TEST_API_TOKEN,
    )

    with TestClient(app) as client:
        # Create provider with 1 key, delete it, then re-add via POST /keys -> auto-discovery
        p_resp = client.post(
            "/cloud/providers",
            headers=AUTH_HEADERS,
            json={"preset": "nvidia_nim", "api_key": "nvapi-initial-secret-1234567890"},
        )
        assert p_resp.status_code == 201
        del_k0 = client.delete("/cloud/providers/nvidia_nim/keys/default", headers=AUTH_HEADERS)
        assert del_k0.status_code == 200
        assert del_k0.json()["deleted"] is True

        k1_resp = client.post(
            "/cloud/providers/nvidia_nim/keys",
            headers=AUTH_HEADERS,
            json={
                "label": "NIM Key 1",
                "api_key": "nvapi-first-enabled-1234567890",
                "rpm_limit": 25,
            },
        )
        assert k1_resp.status_code == 201
        k1 = k1_resp.json()
        assert k1["label"] == "NIM Key 1"
        assert k1["rpm_limit"] == 25
        assert "nvapi-first-enabled" not in json.dumps(k1)

        # Auto-discovery populated the 2 models immediately upon adding first enabled key
        ov1 = client.get("/cloud/overview", headers=AUTH_HEADERS).json()
        assert len(ov1["models"]) == 2
        assert ov1["sync_settings"]["auto_sync_interval_hours"] == 6

        # Add Key 2, patch Key 2, reset Key 2
        k2_resp = client.post(
            "/cloud/providers/nvidia_nim/keys",
            headers=AUTH_HEADERS,
            json={"label": "NIM Backup", "api_key": "nvapi-backup-key-1234567890"},
        )
        assert k2_resp.status_code == 201
        k2_id = k2_resp.json()["id"]

        k2_patch = client.patch(
            f"/cloud/providers/nvidia_nim/keys/{k2_id}",
            headers=AUTH_HEADERS,
            json={"label": "NIM Secondary", "rpm_limit_enabled": False, "enabled": True},
        )
        assert k2_patch.status_code == 200
        assert k2_patch.json()["label"] == "NIM Secondary"
        assert k2_patch.json()["rpm_limit_enabled"] is False

        k2_reset = client.post(
            f"/cloud/providers/nvidia_nim/keys/{k2_id}/reset",
            headers=AUTH_HEADERS,
        )
        assert k2_reset.status_code == 200
        assert k2_reset.json()["key"]["health_status"] == "healthy"

        # Update sync settings
        sync_cfg = client.patch(
            "/cloud/sync-settings",
            headers=AUTH_HEADERS,
            json={"auto_sync_interval_hours": 12},
        )
        assert sync_cfg.status_code == 200
        assert sync_cfg.json()["auto_sync_interval_hours"] == 12

        # Upstream drops nano-8b -> POST /cloud/sync deprecates it -> prune-deprecated removes it
        models_catalog["data"] = [{"id": "qwen/qwen3-coder-480b-a35b-instruct"}]
        sync_all = client.post("/cloud/sync", headers=AUTH_HEADERS)
        assert sync_all.status_code == 200
        assert sync_all.json()["total_deprecated"] == 1

        prune = client.post("/cloud/models/prune-deprecated", headers=AUTH_HEADERS)
        assert prune.status_code == 200
        assert prune.json()["pruned_count"] == 1

        ov2 = client.get("/cloud/overview", headers=AUTH_HEADERS).json()
        assert len(ov2["models"]) == 1
        assert ov2["models"][0]["model_id"] == "qwen/qwen3-coder-480b-a35b-instruct"
        assert ov2["sync_settings"]["last_sync_at"] is not None
        assert "catalog_pipeline" in ov2["providers"][0]
        assert "models_dev_cache" in ov2


def test_patch_model_priority_quality_override_sync_protection_and_reset_to_auto(
    tmp_path: Path,
) -> None:
    cfg = DaemonConfig(db_path=tmp_path / "runtime" / "daemon.db")

    def cloud_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": "qwen/qwen4-35b-a3b",
                            "context_length": 131072,
                            "max_output_tokens": 8192,
                        }
                    ]
                },
            )
        return httpx.Response(404)

    app = create_app(
        config=cfg,
        repo_root=tmp_path,
        policy=PolicyEngine(home_dir=tmp_path, repo_root=tmp_path),
        llm_client=_ScriptedLocalLLM([]),  # type: ignore[arg-type]
        mcp_hub=_EmptyStubHub(),  # type: ignore[arg-type]
        cloud_transport=httpx.MockTransport(cloud_handler),
        api_token=TEST_API_TOKEN,
    )

    with TestClient(app) as client:
        client.post(
            "/cloud/providers",
            headers=AUTH_HEADERS,
            json={"preset": "nvidia_nim", "api_key": "nvapi-override-key-1234567890"},
        )
        sync_res = client.post("/cloud/sync", headers=AUTH_HEADERS)
        assert sync_res.status_code == 200

        ov1 = client.get("/cloud/overview", headers=AUTH_HEADERS).json()
        assert len(ov1["models"]) == 1
        m = ov1["models"][0]
        slug = m["id"]
        auto_q = m["auto_quality_score"]
        assert m["user_overridden_score"] is False
        assert m["priority"] == 100
        assert m["quality_score"] == auto_q
        assert m["effective_quality_score"] == auto_q
        assert m["metadata_source"] == "heuristic"

        # Edit P & Q via PATCH /cloud/models/{slug}
        patch_res = client.patch(
            f"/cloud/models/{slug}",
            headers=AUTH_HEADERS,
            json={"priority": 5, "quality_score": 93},
        )
        assert patch_res.status_code == 200
        patched = patch_res.json()
        assert patched["priority"] == 5
        assert patched["quality_score"] == 93
        assert patched["effective_quality_score"] == 93
        assert patched["user_overridden_score"] is True
        assert patched["auto_quality_score"] == auto_q

        # Subsequent sync MUST NOT overwrite manual priority or quality_score
        sync_res2 = client.post("/cloud/sync", headers=AUTH_HEADERS)
        assert sync_res2.status_code == 200
        ov2 = client.get("/cloud/overview", headers=AUTH_HEADERS).json()
        after_sync = ov2["models"][0]
        assert after_sync["priority"] == 5
        assert after_sync["quality_score"] == 93
        assert after_sync["user_overridden_score"] is True
        assert after_sync["auto_quality_score"] == auto_q

        # Reset to Auto restores auto_quality_score + P100
        reset_res = client.patch(
            f"/cloud/models/{slug}",
            headers=AUTH_HEADERS,
            json={"reset_score_override": True},
        )
        assert reset_res.status_code == 200
        reset_model = reset_res.json()
        assert reset_model["priority"] == 100
        assert reset_model["quality_score"] == auto_q
        assert reset_model["user_overridden_score"] is False
        assert reset_model["priority_override"] is False

        # /models exposes enriched metadata fields
        models_list = client.get("/models", headers=AUTH_HEADERS).json()
        cloud_entry = next(item for item in models_list if item["name"] == slug)
        assert cloud_entry["effective_quality_score"] == auto_q
        assert cloud_entry["metadata_source"] == "heuristic"
        assert cloud_entry["user_overridden_score"] is False
