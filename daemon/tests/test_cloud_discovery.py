"""Hermetic tests for live cloud model discovery, quality ranking, sync, and pruning."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from assistant_agent.cloud.discovery import (
    CloudCatalogSyncService,
    classify_capability,
    score_model_quality,
)
from assistant_agent.cloud.registry import CloudProviderRegistry, CloudValidationError
from assistant_agent.memory.dlp import clear_runtime_secrets


@pytest.fixture(autouse=True)
def _clean_dlp() -> Any:
    clear_runtime_secrets()
    yield
    clear_runtime_secrets()


@pytest.mark.anyio
async def test_openrouter_discovery_free_only_modalities_quota_and_meta_rank(
    tmp_path: Path,
) -> None:
    reg = CloudProviderRegistry(tmp_path / "cloud.json")
    prov = reg.create_provider(preset="openrouter", api_key="sk-or-v1-discovery-1234567890")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/key"):
            return httpx.Response(
                200,
                json={
                    "data": {
                        "label": "free-key",
                        "free_model_daily_requests": 42,
                        "is_free_tier": True,
                    }
                },
            )
        if request.url.path.endswith("/models"):
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": "deepseek/deepseek-r1:free",
                            "name": "DeepSeek R1 Free",
                            "context_length": 163840,
                            "pricing": {"prompt": "0", "completion": "0"},
                            "architecture": {
                                "input_modalities": ["text"],
                                "output_modalities": ["text"],
                            },
                            "supported_parameters": ["tools", "reasoning"],
                        },
                        {
                            "id": "qwen/qwen2.5-vl-72b-instruct:free",
                            "name": "Qwen 2.5 VL 72B Free",
                            "context_length": 32768,
                            "pricing": {"prompt": "0", "completion": "0"},
                            "architecture": {
                                "input_modalities": ["text", "image"],
                                "output_modalities": ["text"],
                            },
                            "supported_parameters": ["tools"],
                        },
                        {
                            "id": "openrouter/free",
                            "name": "OpenRouter Free Auto-Router",
                            "context_length": 128000,
                            "pricing": {"prompt": "0", "completion": "0"},
                            "architecture": {
                                "input_modalities": ["text", "image"],
                                "output_modalities": ["text"],
                            },
                            "supported_parameters": ["tools"],
                        },
                        {
                            "id": "anthropic/claude-opus-4",
                            "name": "Paid Claude Opus",
                            "context_length": 200000,
                            "pricing": {"prompt": "0.000015", "completion": "0.000075"},
                            "architecture": {
                                "input_modalities": ["text", "image"],
                                "output_modalities": ["text"],
                            },
                        },
                        {
                            "id": "openai/text-embedding-3-large:free",
                            "name": "Embedding Model",
                            "pricing": {"prompt": "0", "completion": "0"},
                            "architecture": {
                                "input_modalities": ["text"],
                                "output_modalities": ["embeddings"],
                            },
                        },
                        {
                            "id": "black-forest-labs/flux-1:free",
                            "name": "Image Gen Model",
                            "pricing": {"prompt": "0", "completion": "0"},
                            "architecture": {
                                "input_modalities": ["text"],
                                "output_modalities": ["image"],
                            },
                        },
                        {
                            "id": "openai/whisper-large:free",
                            "name": "Audio Transcribe",
                            "pricing": {"prompt": "0", "completion": "0"},
                            "architecture": {
                                "input_modalities": ["audio"],
                                "output_modalities": ["text"],
                            },
                        },
                    ]
                },
            )
        return httpx.Response(404)

    svc = CloudCatalogSyncService(registry=reg, transport=httpx.MockTransport(handler))
    res = await svc.sync_provider(prov.id)
    assert res.error is None
    assert res.added == 3
    assert res.quota_checked is True

    # Quota updated on the OpenRouter key
    refreshed_prov = reg.get_provider(prov.id)
    assert refreshed_prov.api_keys[0].daily_quota_remaining == 42
    assert refreshed_prov.api_keys[0].quota_checked_at is not None

    models = reg.list_models(provider_id=prov.id)
    by_mid = {m.model_id: m for m in models}
    assert set(by_mid.keys()) == {
        "deepseek/deepseek-r1:free",
        "qwen/qwen2.5-vl-72b-instruct:free",
        "openrouter/free",
    }
    assert by_mid["deepseek/deepseek-r1:free"].capability == "text"
    assert by_mid["deepseek/deepseek-r1:free"].supports_vision is False
    assert by_mid["deepseek/deepseek-r1:free"].supports_reasoning is True
    assert by_mid["deepseek/deepseek-r1:free"].provider_may_log is True
    assert by_mid["deepseek/deepseek-r1:free"].quality_score >= 85

    assert by_mid["qwen/qwen2.5-vl-72b-instruct:free"].capability == "text+vision"
    assert by_mid["qwen/qwen2.5-vl-72b-instruct:free"].supports_vision is True
    assert by_mid["qwen/qwen2.5-vl-72b-instruct:free"].provider_may_log is True

    meta = by_mid["openrouter/free"]
    assert meta.is_meta_router is True
    assert meta.quality_score == 5
    # openrouter/free sorts strictly AFTER explicit models
    assert models[-1].model_id == "openrouter/free"


@pytest.mark.anyio
async def test_gemini_native_v1beta_discovery_filters_generate_content_only(
    tmp_path: Path,
) -> None:
    reg = CloudProviderRegistry(tmp_path / "cloud.json")
    prov = reg.create_provider(preset="gemini", api_key="AIzaSyTestGeminiKey1234567890")
    seen_requests: list[tuple[str, dict[str, str]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_requests.append((str(request.url), dict(request.headers)))
        return httpx.Response(
            200,
            json={
                "models": [
                    {
                        "name": "models/gemini-2.5-pro",
                        "displayName": "Gemini 2.5 Pro",
                        "inputTokenLimit": 1048576,
                        "outputTokenLimit": 65536,
                        "supportedGenerationMethods": ["generateContent", "countTokens"],
                    },
                    {
                        "name": "models/gemini-2.5-flash-lite",
                        "displayName": "Gemini 2.5 Flash-Lite",
                        "inputTokenLimit": 1048576,
                        "outputTokenLimit": 65536,
                        "supportedGenerationMethods": ["generateContent"],
                    },
                    {
                        "name": "models/text-embedding-004",
                        "displayName": "Text Embedding 004",
                        "supportedGenerationMethods": ["embedContent"],
                    },
                    {
                        "name": "models/gemini-2.5-flash-preview-tts",
                        "displayName": "Gemini TTS",
                        "supportedGenerationMethods": ["generateContent"],
                    },
                    {
                        "name": "models/imagen-3.0-generate-002",
                        "displayName": "Imagen 3",
                        "supportedGenerationMethods": ["predict"],
                    },
                    {
                        "name": "models/gemini-2.0-flash-live-001",
                        "displayName": "Gemini Live",
                        "supportedGenerationMethods": ["bidiGenerateContent", "generateContent"],
                    },
                ]
            },
        )

    svc = CloudCatalogSyncService(registry=reg, transport=httpx.MockTransport(handler))
    res = await svc.sync_provider(prov.id)
    assert res.error is None
    assert res.added == 2

    # Must call native /v1beta/models (NOT /openai/models) with x-goog-api-key
    gemini_requests = [(u, h) for u, h in seen_requests if "googleapis.com" in u]
    assert len(gemini_requests) == 1
    url, hdrs = gemini_requests[0]
    assert url == "https://generativelanguage.googleapis.com/v1beta/models"
    assert hdrs["x-goog-api-key"] == "AIzaSyTestGeminiKey1234567890"

    by_mid = {m.model_id: m for m in reg.list_models(provider_id=prov.id)}
    assert set(by_mid.keys()) == {"gemini-2.5-pro", "gemini-2.5-flash-lite"}
    assert by_mid["gemini-2.5-pro"].capability == "text+vision"
    assert by_mid["gemini-2.5-pro"].quality_score >= 85
    assert 40 <= by_mid["gemini-2.5-flash-lite"].quality_score <= 64


@pytest.mark.anyio
async def test_nim_discovery_sync_deprecation_manual_preservation_and_prune(
    tmp_path: Path,
) -> None:
    reg = CloudProviderRegistry(tmp_path / "cloud.json")
    prov = reg.create_provider(preset="nvidia_nim", api_key="nvapi-nim-sync-key-1234567890")
    manual_m = reg.create_model(
        provider_id=prov.id,
        model_id="custom/manual-kept-model",
        display_name="Manual Model",
        priority=3,
    )

    nim_catalog = {
        "data": [
            {"id": "nvidia/llama-3.1-nemotron-nano-8b-v1"},
            {"id": "nvidia/llama-3.2-nv-embedqa-1b-v2"},
            {"id": "nvidia/llama-3.2-nv-rerankqa-1b-v2"},
            {"id": "openai/whisper-large-v3"},
            {"id": "nvidia/riva-translate-4b"},
            {"id": "mistralai/pixtral-12b-2409", "input_modalities": ["text", "image"]},
            {"id": "qwen/qwen3-235b-a22b"},
        ]
    }

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=nim_catalog)

    svc = CloudCatalogSyncService(registry=reg, transport=httpx.MockTransport(handler))
    res1 = await svc.sync_provider(prov.id)
    assert res1.error is None
    assert res1.added == 3

    by_mid = {m.model_id: m for m in reg.list_models(provider_id=prov.id)}
    assert "nvidia/llama-3.1-nemotron-nano-8b-v1" in by_mid
    assert "mistralai/pixtral-12b-2409" in by_mid
    assert "qwen/qwen3-235b-a22b" in by_mid
    assert by_mid["mistralai/pixtral-12b-2409"].capability == "text+vision"
    assert by_mid["qwen/qwen3-235b-a22b"].capability == "text"
    # Non-chat models stripped
    for excluded in (
        "nvidia/llama-3.2-nv-embedqa-1b-v2",
        "nvidia/llama-3.2-nv-rerankqa-1b-v2",
        "openai/whisper-large-v3",
        "nvidia/riva-translate-4b",
    ):
        assert excluded not in by_mid

    # User overrides enabled=False & priority=2 on qwen3-235b
    qwen_slug = by_mid["qwen/qwen3-235b-a22b"].id
    reg.update_model(qwen_slug, enabled=False, priority=2)

    # Second sync: nano-8b vanishes from upstream; qwen3-235b remains in live list
    nim_catalog["data"] = [
        {"id": "mistralai/pixtral-12b-2409", "input_modalities": ["text", "image"]},
        {"id": "qwen/qwen3-235b-a22b"},
    ]
    res2 = await svc.sync_provider(prov.id)
    assert res2.deprecated == 1
    assert res2.updated == 2

    # User overrides preserved on qwen3-235b
    qwen_after = reg.get_model(qwen_slug)
    assert qwen_after.enabled is False
    assert qwen_after.priority == 2
    assert qwen_after.priority_override is True

    # Vanished discovered model is marked deprecated & disabled
    nano_slug = by_mid["nvidia/llama-3.1-nemotron-nano-8b-v1"].id
    nano_after = reg.get_model(nano_slug)
    assert nano_after.deprecated is True
    assert nano_after.enabled is False

    # Manual model is completely untouched
    manual_after = reg.get_model(manual_m.id)
    assert manual_after.deprecated is False
    assert manual_after.enabled is True
    assert manual_after.source == "manual"

    # Prune deletes deprecated discovered models and leaves manual & active models
    pruned = reg.prune_deprecated_models()
    assert pruned == [nano_slug]
    assert [m.id for m in reg.list_models(provider_id=prov.id)] == [
        qwen_slug,
        manual_m.id,
        by_mid["mistralai/pixtral-12b-2409"].id,
    ]


@pytest.mark.anyio
async def test_periodic_auto_sync_interval_and_due_check(tmp_path: Path) -> None:
    reg = CloudProviderRegistry(tmp_path / "cloud.json")
    reg.create_provider(preset="nvidia_nim", api_key="nvapi-auto-sync-1234567890")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"id": "qwen/qwen3-coder-480b-a35b-instruct"}]})

    svc = CloudCatalogSyncService(registry=reg, transport=httpx.MockTransport(handler))

    # Default interval is 6h and last_sync_at is None -> due
    assert reg.get_sync_settings().auto_sync_interval_hours == 6
    assert svc.is_sync_due() is True

    out = await svc.run_auto_sync_if_due()
    assert out is not None
    assert out.total_added == 1
    # Just synced -> no longer due
    assert svc.is_sync_due() is False

    # Backdate last_sync_at by 7 hours -> due again
    stale_ts = (datetime.now(UTC) - timedelta(hours=7)).isoformat()
    reg.update_sync_settings(last_sync_at=stale_ts)
    assert svc.is_sync_due() is True

    # Set interval to 0 (Off) -> never due; invalid interval rejected
    reg.update_sync_settings(auto_sync_interval_hours=0)
    assert svc.is_sync_due() is False
    assert await svc.run_auto_sync_if_due() is None
    with pytest.raises(CloudValidationError):
        reg.update_sync_settings(auto_sync_interval_hours=5)


def test_quality_score_tiers() -> None:
    assert score_model_quality("openrouter/free") == (5, True)
    assert score_model_quality("deepseek/deepseek-r1:free")[0] >= 85
    assert score_model_quality("nvidia/nemotron-3-ultra")[0] >= 85
    assert 65 <= score_model_quality("google/gemini-2.5-flash")[0] <= 84
    assert 40 <= score_model_quality("google/gemma-4-26b")[0] <= 64
    assert 10 <= score_model_quality("qwen/qwen3-1.7b")[0] <= 39
    assert 84 <= score_model_quality("moonshotai/kimi-k3.1-pro")[0] <= 94
    assert 84 <= score_model_quality("stepfun-ai/step-5-preview")[0] <= 94
    assert 84 <= score_model_quality("nvidia/nemotron-3.5-super-vl-120b-a12b")[0] <= 88
    assert 66 <= score_model_quality("qwen/qwen4-35b-a3b")[0] <= 74
    assert 66 <= score_model_quality("z-ai/glm-5.3-flash")[0] <= 74
    assert 66 <= score_model_quality("minimaxai/minimax-m3.1-flash")[0] <= 74
    assert 30 <= score_model_quality("nvidia/nemotron-3.5-bolt-e4b")[0] <= 46
    assert classify_capability("nvidia/nemotron-3-nano-omni-30b-a3b-reasoning") == "text+vision"
    assert (
        classify_capability("vendor/model", input_modalities=["text", "image/*"]) == "text+vision"
    )


@pytest.mark.anyio
async def test_models_dev_etag_304_ngc_fallback_and_tightened_filter(tmp_path: Path) -> None:
    reg = CloudProviderRegistry(tmp_path / "credentials" / "cloud_providers.json")
    prov = reg.create_provider(preset="nvidia_nim", api_key="nvapi-models-dev-1234567890")
    cache_path = tmp_path / "cache" / "models_dev.json"

    models_dev_payload = {
        "nvidia": {
            "id": "nvidia",
            "name": "Nvidia",
            "models": {
                "moonshotai/kimi-k3.1-pro": {
                    "id": "moonshotai/kimi-k3.1-pro",
                    "tool_call": True,
                    "reasoning": True,
                    "modalities": {"input": ["text", "image/*"], "output": ["text"]},
                    "limit": {"context": 262144, "output": 16384},
                },
                "qwen/qwen4-35b-a3b": {
                    "id": "qwen/qwen4-35b-a3b",
                    "tool_call": True,
                    "reasoning": True,
                    "modalities": {"input": ["text"], "output": ["text"]},
                    "limit": {"context": 131072, "output": 8192},
                },
                "nvidia/nemotron-3.5-super-vl-120b-a12b": {
                    "id": "nvidia/nemotron-3.5-super-vl-120b-a12b",
                    "tool_call": True,
                    "reasoning": True,
                    "modalities": {"input": ["text", "image"], "output": ["text"]},
                    "limit": {"context": 258048, "output": 16384},
                },
                "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning": {
                    "id": "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning",
                    "tool_call": True,
                    "reasoning": True,
                    "modalities": {"input": ["text", "image"], "output": ["text"]},
                    "limit": {"context": 131072, "output": 8192},
                },
                "vendor/non-chat-via-output-modality": {
                    "id": "vendor/non-chat-via-output-modality",
                    "tool_call": False,
                    "reasoning": False,
                    "modalities": {"input": ["text"], "output": ["embeddings"]},
                    "limit": {"context": 8192, "output": 1024},
                },
            },
        },
        "zhipuai": {
            "id": "zhipuai",
            "models": {
                "glm-5.3-flash": {
                    "id": "glm-5.3-flash",
                    "tool_call": True,
                    "reasoning": False,
                    "modalities": {"input": ["text"], "output": ["text"]},
                    "limit": {"context": 131072, "output": 4096},
                }
            },
        },
    }

    nim_models = [
        {"id": "moonshotai/kimi-k3.1-pro"},
        {"id": "stepfun-ai/step-5-preview"},
        {"id": "nvidia/nemotron-3.5-super-vl-120b-a12b"},
        {"id": "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning"},
        {"id": "qwen/qwen4-35b-a3b"},
        {"id": "z-ai/glm-5.3-flash"},
        {"id": "minimaxai/minimax-m3.1-flash"},
        {"id": "nvidia/nemotron-3.5-bolt-e4b"},
        # Tightened Layer 3 non-chat exclusions:
        {"id": "nvidia/ai-synthetic-video-detector"},
        {"id": "fastino/gliner2-pii"},
        {"id": "perplexity-ai/pplx-decider-v1.3"},
        {"id": "nvidia/ising-calibration-1.5-31b"},
        {"id": "bigcode/starcoder2-15b"},
        {"id": "vendor/non-chat-via-output-modality"},
    ]

    md_requests: list[str | None] = []
    ngc_mode = {"status": 404}

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "models.dev/api.json" in url:
            if_none = request.headers.get("if-none-match")
            md_requests.append(if_none)
            if if_none == '"etag-v1"':
                return httpx.Response(304)
            return httpx.Response(
                200,
                headers={"ETag": '"etag-v1"'},
                json=models_dev_payload,
            )
        if "api.ngc.nvidia.com" in url:
            if ngc_mode["status"] == 200:
                return httpx.Response(
                    200,
                    json={
                        "results": [
                            {
                                "id": "stepfun-ai/step-5-preview",
                                "contextLength": 200000,
                                "maxOutputTokens": 12288,
                                "inputModalities": ["text", "image"],
                                "supports_tools": True,
                                "supports_reasoning": True,
                            }
                        ]
                    },
                )
            return httpx.Response(ngc_mode["status"], json={"error": "unavailable"})
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": nim_models})
        return httpx.Response(404)

    svc = CloudCatalogSyncService(
        registry=reg,
        transport=httpx.MockTransport(handler),
        models_dev_cache_path=cache_path,
    )

    # First sync: NGC returns 404 (non-fatal!), models.dev returns 200 + writes atomic cache
    res1 = await svc.sync_provider(prov.id)
    assert res1.error is None
    assert res1.added == 8
    assert md_requests == [None]
    assert cache_path.is_file()
    saved_cache = json.loads(cache_path.read_text(encoding="utf-8"))
    assert saved_cache["etag"] == '"etag-v1"'
    assert saved_cache["fetched_at"]

    summary = svc.get_models_dev_cache_summary()
    assert summary.available is True
    assert summary.provider_count == 2
    assert summary.model_count == 6

    prov_after_1 = reg.get_provider(prov.id)
    assert prov_after_1.catalog_pipeline == "NVIDIA NIM /models + models.dev"

    by_mid = {m.model_id: m for m in reg.list_models(provider_id=prov.id)}
    for excluded in (
        "nvidia/ai-synthetic-video-detector",
        "fastino/gliner2-pii",
        "perplexity-ai/pplx-decider-v1.3",
        "nvidia/ising-calibration-1.5-31b",
        "bigcode/starcoder2-15b",
        "vendor/non-chat-via-output-modality",
    ):
        assert excluded not in by_mid

    kimi = by_mid["moonshotai/kimi-k3.1-pro"]
    assert kimi.context_window == 262144
    assert kimi.max_output_tokens == 16384
    assert kimi.supports_vision is True
    assert kimi.supports_tools is True
    assert kimi.supports_reasoning is True
    assert kimi.metadata_source == "models_dev"
    assert 84 <= kimi.quality_score <= 94

    glm = by_mid["z-ai/glm-5.3-flash"]
    assert glm.metadata_source == "models_dev"
    assert glm.context_window == 131072
    assert 66 <= glm.quality_score <= 74

    omni = by_mid["nvidia/nemotron-3-nano-omni-30b-a3b-reasoning"]
    assert omni.capability == "text+vision"
    assert omni.supports_vision is True
    assert omni.supports_reasoning is True

    bolt = by_mid["nvidia/nemotron-3.5-bolt-e4b"]
    assert bolt.metadata_source == "heuristic"
    assert 30 <= bolt.quality_score <= 46

    # Second sync: models.dev sends If-None-Match -> 304 Not Modified reuses local cache,
    # and NGC returns 200 enriching step-5-preview with ngc_catalog!
    ngc_mode["status"] = 200
    res2 = await svc.sync_provider(prov.id)
    assert res2.error is None
    assert md_requests == [None, '"etag-v1"']

    prov_after_2 = reg.get_provider(prov.id)
    assert prov_after_2.catalog_pipeline == "NVIDIA NIM /models + NGC Catalog + models.dev"

    step5 = reg.get_model(by_mid["stepfun-ai/step-5-preview"].id)
    assert step5.metadata_source == "ngc_catalog"
    assert step5.context_window == 200000
    assert step5.supports_vision is True
    assert step5.supports_reasoning is True
