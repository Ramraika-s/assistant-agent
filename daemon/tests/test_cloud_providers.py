"""Hermetic unit tests for cloud provider vault (0600), DLP, PII redaction, and adapters."""

from __future__ import annotations

import json
import stat
from pathlib import Path
from typing import Any

import httpx
import pytest

from assistant_agent.cloud import (
    CLOUD_PROVIDER_PRESETS,
    AnthropicMessagesAdapter,
    CloudAdapterError,
    CloudProviderRegistry,
    OpenAICompatibleAdapter,
    mask_api_key,
    sanitize_outbound_messages,
)
from assistant_agent.memory.dlp import (
    clear_runtime_secrets,
    contains_runtime_secret,
    redact_secrets,
    register_runtime_secret,
)


@pytest.fixture(autouse=True)
def _clean_dlp() -> Any:
    clear_runtime_secrets()
    yield
    clear_runtime_secrets()


def test_vault_0600_permissions_masked_keys_and_dlp_sync(tmp_path: Path) -> None:
    vault_path = tmp_path / "credentials" / "cloud_providers.json"
    registry = CloudProviderRegistry(vault_path)

    nim_secret = "nvapi-super-secret-token-1234567890abcd"
    prov = registry.create_provider(
        preset="nvidia_nim",
        api_key=nim_secret,
    )
    assert prov.id == "nvidia_nim"
    assert prov.adapter == "openai_compatible"
    assert prov.base_url == "https://integrate.api.nvidia.com/v1"
    assert prov.rpm_limit_enabled is True
    assert prov.rpm_limit == 40
    assert prov.redact_pii is True

    # Strict 0600 permissions on disk
    assert vault_path.exists()
    mode = stat.S_IMODE(vault_path.stat().st_mode)
    assert mode == 0o600

    # Safe dict never leaks raw API key
    safe = prov.to_safe_dict()
    assert safe["api_key_set"] is True
    assert safe["api_key_masked"] == mask_api_key(nim_secret)
    assert nim_secret not in json.dumps(safe)
    assert "api_key" not in safe

    # Exact secret automatically registered in DLP
    assert contains_runtime_secret(f"leak: {nim_secret}") is True
    assert nim_secret not in redact_secrets(f"leak: {nim_secret}")

    # Default budgets are $2.00 and 200,000 tokens
    budgets = registry.get_budgets()
    assert budgets.daily_usd_cap == 2.00
    assert budgets.daily_token_cap == 200_000
    assert budgets.auto_spillover_to_paid is True

    # Reload from disk re-registers DLP secrets
    clear_runtime_secrets()
    assert contains_runtime_secret(nim_secret) is False
    reloaded = CloudProviderRegistry(vault_path)
    assert len(reloaded.list_providers()) == 1
    assert contains_runtime_secret(nim_secret) is True

    # Updating key unregisters old key and registers new key
    new_secret = "nvapi-rotated-secret-999988887777wxyz"
    reloaded.update_provider("nvidia_nim", api_key=new_secret)
    assert contains_runtime_secret(nim_secret) is False
    assert contains_runtime_secret(new_secret) is True

    # Deleting provider unregisters key
    reloaded.delete_provider("nvidia_nim")
    assert contains_runtime_secret(new_secret) is False


def test_builtin_provider_presets_present() -> None:
    expected = {
        "nvidia_nim",
        "openrouter",
        "gemini",
        "openai",
        "groq",
        "deepseek",
        "anthropic",
        "custom",
    }
    assert set(CLOUD_PROVIDER_PRESETS.keys()) == expected
    assert CLOUD_PROVIDER_PRESETS["anthropic"].adapter == "anthropic"
    assert CLOUD_PROVIDER_PRESETS["anthropic"].default_anthropic_version == "2026-10-21"
    assert CLOUD_PROVIDER_PRESETS["openrouter"].optional_headers == (
        "HTTP-Referer",
        "X-OpenRouter-Title",
    )


def test_outbound_secret_dlp_and_optional_pii_redaction() -> None:
    runtime_pat = "github_pat_11ABCDEFG_supersecret987654321"
    register_runtime_secret(runtime_pat)

    messages = [
        {"role": "system", "content": "Help the user at /home/shivam/Desktop/project."},
        {
            "role": "user",
            "content": [
                {
                    "type": "text",
                    "text": (
                        f"Email alice@example.com with repo /home/shivam/notes.md "
                        f"and token {runtime_pat} and sk-ant-secret1234567890"
                    ),
                },
                {
                    "type": "image_url",
                    "image_url": {"url": "data:image/png;base64,iVBORw0KGgoAAAANS"},
                },
            ],
        },
    ]

    # Free-tier with redact_pii=True: redacts secrets AND emails + /home/<user> paths
    res_pii = sanitize_outbound_messages(messages, redact_pii=True)
    assert res_pii.secrets_redacted is True
    assert res_pii.pii_redacted is True
    sys_text = res_pii.messages[0]["content"]
    user_text = res_pii.messages[1]["content"][0]["text"]
    img_url = res_pii.messages[1]["content"][1]["image_url"]["url"]
    assert "/home/[REDACTED_USER]/Desktop/project" in sys_text
    assert "shivam" not in sys_text
    assert "alice@example.com" not in user_text
    assert "[REDACTED_EMAIL]" in user_text
    assert "/home/[REDACTED_USER]/notes.md" in user_text
    assert runtime_pat not in user_text
    assert "sk-ant-secret1234567890" not in user_text
    assert "[REDACTED_SECRET]" in user_text
    assert img_url == "data:image/png;base64,iVBORw0KGgoAAAANS"

    # Paid-tier with redact_pii=False: STILL enforces secret DLP, preserves email & path
    res_no_pii = sanitize_outbound_messages(messages, redact_pii=False)
    assert res_no_pii.secrets_redacted is True
    assert res_no_pii.pii_redacted is False
    user_text_no_pii = res_no_pii.messages[1]["content"][0]["text"]
    assert "alice@example.com" in user_text_no_pii
    assert "/home/shivam/notes.md" in user_text_no_pii
    assert runtime_pat not in user_text_no_pii
    assert "sk-ant-secret1234567890" not in user_text_no_pii


@pytest.mark.anyio
async def test_openai_compatible_adapter_completions_tools_and_probe(tmp_path: Path) -> None:
    reg = CloudProviderRegistry(tmp_path / "cloud.json")
    prov = reg.create_provider(
        preset="openrouter",
        api_key="sk-or-test-key-1234567890",
        extra_headers={"HTTP-Referer": "http://localhost:8787"},
    )
    model = reg.create_model(
        provider_id=prov.id,
        model_id="deepseek/deepseek-r1:free",
        display_name="DeepSeek R1 Free",
    )

    captured_requests: list[tuple[str, dict[str, str], dict[str, Any]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        captured_requests.append((str(request.url), dict(request.headers), body))
        if body.get("max_tokens") == 16:
            return httpx.Response(
                200,
                json={
                    "model": model.model_id,
                    "choices": [{"message": {"role": "assistant", "content": "OK"}}],
                    "usage": {"prompt_tokens": 5, "completion_tokens": 1, "total_tokens": 6},
                },
            )
        return httpx.Response(
            200,
            json={
                "model": model.model_id,
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": "",
                            "reasoning_content": "Let me inspect disk.",
                            "tool_calls": [
                                {
                                    "id": "call_1",
                                    "type": "function",
                                    "function": {
                                        "name": "fedora_sys__disk_usage",
                                        "arguments": '{"path": "/"}',
                                    },
                                }
                            ],
                        }
                    }
                ],
                "usage": {"prompt_tokens": 42, "completion_tokens": 18, "total_tokens": 60},
            },
        )

    adapter = OpenAICompatibleAdapter(transport=httpx.MockTransport(handler))
    probe = await adapter.test_model(prov, model)
    assert probe.ok is True
    assert probe.status_code == 200

    resp = await adapter.chat_completion(
        prov,
        model,
        [{"role": "user", "content": "Check disk"}],
        tools=[
            {
                "type": "function",
                "function": {
                    "name": "fedora_sys__disk_usage",
                    "description": "Disk usage",
                    "parameters": {"type": "object", "properties": {}},
                },
            }
        ],
    )
    assert resp.reasoning_content == "Let me inspect disk."
    assert len(resp.tool_calls) == 1
    assert resp.tool_calls[0].name == "fedora_sys__disk_usage"
    assert resp.tool_calls[0].arguments_raw == '{"path": "/"}'
    assert resp.prompt_tokens == 42
    assert resp.completion_tokens == 18
    assert resp.total_tokens == 60

    url, headers, payload = captured_requests[1]
    assert url == "https://openrouter.ai/api/v1/chat/completions"
    assert headers["authorization"] == "Bearer sk-or-test-key-1234567890"
    assert headers["http-referer"] == "http://localhost:8787"
    assert payload["model"] == "deepseek/deepseek-r1:free"
    # Cloud sampling safety: omit temperature, top_p, and top_k unless explicitly set
    assert "temperature" not in payload
    assert "top_p" not in payload
    assert "top_k" not in payload


@pytest.mark.anyio
async def test_anthropic_messages_adapter_2026_10_21_compliance_and_tools(tmp_path: Path) -> None:
    reg = CloudProviderRegistry(tmp_path / "cloud.json")
    prov = reg.create_provider(
        preset="anthropic",
        api_key="sk-ant-api03-test-key-1234567890",
        anthropic_version="2026-10-21",
    )
    model = reg.create_model(
        provider_id=prov.id,
        model_id="claude-sonnet-4-6",
        display_name="Claude Sonnet",
        pool="paid",
        input_cost_per_1m_usd=3.0,
        output_cost_per_1m_usd=15.0,
    )

    seen_payloads: list[dict[str, Any]] = []
    seen_headers: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen_payloads.append(body)
        seen_headers.append(dict(request.headers))
        return httpx.Response(
            200,
            json={
                "id": "msg_1",
                "type": "message",
                "role": "assistant",
                "model": "claude-sonnet-4-6",
                "content": [
                    {"type": "thinking", "thinking": "Thinking step."},
                    {"type": "text", "text": "Checking files now."},
                    {
                        "type": "tool_use",
                        "id": "toolu_abc",
                        "name": "files_rag__list_directory",
                        "input": {"path": "~/Documents"},
                    },
                ],
                "usage": {"input_tokens": 110, "output_tokens": 35},
            },
        )

    adapter = AnthropicMessagesAdapter(transport=httpx.MockTransport(handler))
    messages = [
        {"role": "system", "content": "Be concise."},
        {"role": "user", "content": "List my docs"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "toolu_prev",
                    "type": "function",
                    "function": {"name": "cloud__status", "arguments": "{}"},
                }
            ],
        },
        {
            "role": "tool",
            "tool_call_id": "toolu_prev",
            "name": "cloud__status",
            "content": '{"ok":true}',
        },
        {"role": "user", "content": "Now list docs."},
    ]
    tools = [
        {
            "type": "function",
            "function": {
                "name": "files_rag__list_directory",
                "description": "List directory",
                "parameters": {
                    "type": "object",
                    "properties": {"path": {"type": "string"}},
                    "required": ["path"],
                },
            },
        }
    ]

    resp = await adapter.chat_completion(prov, model, messages, tools=tools, max_tokens=1024)
    assert resp.content == "Checking files now."
    assert resp.reasoning_content == "Thinking step."
    assert len(resp.tool_calls) == 1
    assert resp.tool_calls[0].id == "toolu_abc"
    assert resp.tool_calls[0].name == "files_rag__list_directory"
    assert json.loads(resp.tool_calls[0].arguments_raw) == {"path": "~/Documents"}
    assert resp.prompt_tokens == 110
    assert resp.completion_tokens == 35
    assert resp.total_tokens == 145

    hdrs = seen_headers[0]
    assert hdrs["x-api-key"] == "sk-ant-api03-test-key-1234567890"
    assert hdrs["anthropic-version"] == "2026-10-21"

    payload = seen_payloads[0]
    # 2026-10-21 compliance: MUST omit temperature, top_p, and top_k
    assert "temperature" not in payload
    assert "top_p" not in payload
    assert "top_k" not in payload
    assert payload["system"] == "Be concise."
    assert payload["tools"][0]["input_schema"]["required"] == ["path"]
    # Consecutive tool_result + user message merged into single alternating user turn
    roles = [m["role"] for m in payload["messages"]]
    assert roles == ["user", "assistant", "user"]
    assert payload["messages"][1]["content"][0]["type"] == "tool_use"
    assert payload["messages"][2]["content"][0]["type"] == "tool_result"

    # Also test error classification on 401
    def err_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": {"message": "invalid x-api-key"}})

    err_adapter = AnthropicMessagesAdapter(transport=httpx.MockTransport(err_handler))
    with pytest.raises(CloudAdapterError) as exc_info:
        await err_adapter.chat_completion(prov, model, [{"role": "user", "content": "hi"}])
    assert exc_info.value.status_code == 401
    assert exc_info.value.hard_error is True


def test_legacy_single_key_vault_migration_and_multi_key_dlp(tmp_path: Path) -> None:
    vault_path = tmp_path / "credentials" / "cloud_providers.json"
    vault_path.parent.mkdir(parents=True, exist_ok=True)
    legacy_secret = "nvapi-legacy-secret-1234567890abcd"
    vault_path.write_text(
        json.dumps(
            {
                "version": 1,
                "budgets": {
                    "daily_usd_cap": 2.0,
                    "daily_token_cap": 200000,
                    "auto_spillover_to_paid": True,
                },
                "providers": [
                    {
                        "id": "nvidia_nim",
                        "name": "NVIDIA NIM",
                        "preset": "nvidia_nim",
                        "adapter": "openai_compatible",
                        "base_url": "https://integrate.api.nvidia.com/v1",
                        "api_key": legacy_secret,
                        "enabled": True,
                        "rpm_limit_enabled": True,
                        "rpm_limit": 40,
                        "rpd_limit_enabled": True,
                        "rpd_limit": 500,
                        "redact_pii": True,
                    }
                ],
                "models": [],
            }
        ),
        encoding="utf-8",
    )
    vault_path.chmod(0o644)  # Deliberately loose permissions; load() must enforce 0600

    reg = CloudProviderRegistry(vault_path)
    assert stat.S_IMODE(vault_path.stat().st_mode) == 0o600

    prov = reg.get_provider("nvidia_nim")
    assert len(prov.api_keys) == 1
    assert prov.api_keys[0].id == "default"
    assert prov.api_keys[0].label == "Primary Key"
    assert prov.api_keys[0].api_key == legacy_secret
    assert prov.api_keys[0].rpm_limit == 40
    assert prov.api_keys[0].rpd_limit_enabled is True
    assert prov.api_keys[0].rpd_limit == 500
    assert contains_runtime_secret(legacy_secret) is True

    # Add second key and verify both keys are registered in exact-secret DLP and vault stays 0600
    second_secret = "nvapi-backup-secret-9988776655abcd"
    k2, is_first = reg.add_provider_key(
        "nvidia_nim",
        api_key=second_secret,
        label="NIM Backup",
        rpm_limit=30,
    )
    assert is_first is False
    assert k2.label == "NIM Backup"
    assert stat.S_IMODE(vault_path.stat().st_mode) == 0o600
    assert contains_runtime_secret(legacy_secret) is True
    assert contains_runtime_secret(second_secret) is True

    # Safe dict exposes masked api_keys without leaking raw secrets
    safe = reg.get_provider("nvidia_nim").to_safe_dict()
    assert len(safe["api_keys"]) == 2
    serialized_safe = json.dumps(safe)
    assert legacy_secret not in serialized_safe
    assert second_secret not in serialized_safe

    # Deleting Key 2 removes only Key 2 from DLP
    reg.delete_provider_key("nvidia_nim", k2.id)
    assert contains_runtime_secret(legacy_secret) is True
    assert contains_runtime_secret(second_secret) is False
