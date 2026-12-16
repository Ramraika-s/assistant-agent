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
    assert primary.temperature == 1.0
    assert primary.top_p == 1.0
    assert primary.top_k == 0
    assert primary.min_p == 0.0
    assert primary.repeat_penalty == 1.0
    assert primary.presence_penalty == 0.0
    assert primary.reasoning_effort == "low"

    primary_deep = cfg.get_profile("primary_deep")
    assert primary_deep.model == "primary"
    assert primary_deep.reasoning_effort == "medium"

    fast = cfg.get_profile("fast")
    assert fast.model == "fast"
    assert fast.top_p == 0.95
    assert fast.top_k == 20
    assert fast.enable_thinking is False

    vision = cfg.get_profile("vision")
    assert vision.model == "vision"
    assert vision.temperature == 0.7
    assert vision.top_p == 0.8
    assert vision.top_k == 20
    assert vision.presence_penalty == 1.5
    assert vision.enable_thinking is False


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
