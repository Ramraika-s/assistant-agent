"""Tests for daemon configuration and localhost-only invariants."""

from pathlib import Path

import pytest
from pydantic import ValidationError

from assistant_agent.config import DaemonConfig


def test_default_config_and_profiles() -> None:
    cfg = DaemonConfig()
    assert cfg.daemon_host == "127.0.0.1"
    assert cfg.daemon_port == 8787
    assert cfg.llm_base_url == "http://127.0.0.1:8080/v1"
    assert cfg.db_path == Path("runtime/assistant_agent.db")
    assert set(cfg.model_profiles.keys()) == {"primary", "primary_deep", "fast", "vision"}

    primary = cfg.get_profile("primary")
    assert primary.model == "primary"
    assert primary.short_label == "GPT-OSS (20B)"
    assert primary.temperature == 1.0
    assert primary.top_p == 1.0
    assert primary.top_k == 0
    assert primary.min_p == 0.01
    assert primary.supports_parallel_tool_calls is False
    assert primary.resource_pool == "local_gpu"
    assert primary.repeat_penalty == 1.0
    assert primary.presence_penalty == 0.0
    assert primary.reasoning_effort == "low"
    assert primary.thinking_mode == "effort"
    assert primary.thinking_options == ["low", "medium", "high"]
    assert primary.default_thinking == "medium"
    assert primary.context_window == 32768
    assert primary.supports_tools is True
    assert primary.supports_vision is False

    primary_deep = cfg.get_profile("primary_deep")
    assert primary_deep.model == "primary"
    assert primary_deep.reasoning_effort == "medium"
    assert primary_deep.default_thinking == "high"
    assert primary_deep.hidden_in_selector is True

    fast = cfg.get_profile("fast")
    assert fast.model == "fast"
    assert fast.short_label == "Qwen 3.5 (4B)"
    assert fast.temperature == 0.7
    assert fast.top_p == 0.8
    assert fast.top_k == 20
    assert fast.presence_penalty == 1.5
    assert fast.enable_thinking is False
    assert fast.thinking_mode == "toggle"
    assert fast.thinking_options == ["off", "on"]
    assert fast.default_thinking == "off"
    assert fast.context_window == 32768
    assert fast.supports_tools is True
    assert fast.supports_vision is True

    vision = cfg.get_profile("vision")
    assert vision.model == "vision"
    assert vision.short_label == "Qwen 3.5 (9B)"
    assert vision.temperature == 0.7
    assert vision.top_p == 0.8
    assert vision.top_k == 20
    assert vision.presence_penalty == 1.5
    assert vision.enable_thinking is False
    assert vision.thinking_mode == "toggle"
    assert vision.thinking_options == ["off", "on"]
    assert vision.default_thinking == "off"
    assert vision.context_window == 65536
    assert vision.supports_tools is True
    assert vision.supports_vision is True

    # Profile/thinking resolution reconciles cross-mode values cleanly
    _, eff_fast_default = cfg.resolve_profile_and_effort(
        "fast", None, user_default_reasoning_effort="medium"
    )
    assert eff_fast_default == "off"
    _, eff_fast_on = cfg.resolve_profile_and_effort("fast", "on")
    assert eff_fast_on == "on"
    _, eff_vision_cross = cfg.resolve_profile_and_effort("vision", "high")
    assert eff_vision_cross == "off"


def test_accepts_loopback_hosts_and_urls() -> None:
    cfg_v6 = DaemonConfig(daemon_host="::1", llm_base_url="http://[::1]:8080/v1")
    assert cfg_v6.daemon_host == "::1"

    cfg_lh = DaemonConfig(llm_base_url="http://localhost:8080/v1")
    assert cfg_lh.llm_base_url == "http://localhost:8080/v1"


@pytest.mark.parametrize(
    "bad_host",
    ["0.0.0.0", "::", "localhost", "192.168.1.10", "example.com"],
)
def test_rejects_non_loopback_daemon_host(bad_host: str) -> None:
    with pytest.raises(ValidationError):
        DaemonConfig(daemon_host=bad_host)


@pytest.mark.parametrize(
    "bad_url",
    [
        "https://api.openai.com/v1",
        "https://api.anthropic.com/v1",
        "http://0.0.0.0:8080/v1",
        "http://192.168.1.50:8080/v1",
        "http://127.0.0.1@api.openai.com/v1",
        "ftp://127.0.0.1:8080/v1",
    ],
)
def test_rejects_non_loopback_or_cloud_llm_urls(bad_url: str) -> None:
    with pytest.raises(ValidationError):
        DaemonConfig(llm_base_url=bad_url)


def test_rejects_unknown_default_profile() -> None:
    with pytest.raises(ValidationError):
        DaemonConfig(default_profile="nonexistent")
