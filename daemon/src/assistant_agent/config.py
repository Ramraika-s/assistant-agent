"""Configuration models and localhost-only invariants for assistant-agent."""

from __future__ import annotations

import ipaddress
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

ALLOWED_DAEMON_HOSTS = frozenset({"127.0.0.1", "::1"})


ThinkingMode = Literal["effort", "toggle", "none"]
SessionReasoningEffort = Literal["low", "medium", "high", "xhigh"]
ThinkingLevel = Literal["low", "medium", "high", "xhigh", "off", "on"]
PromptTier = Literal["compact", "full"]
PromptFamily = Literal["flat", "markdown", "xml"]


class ModelProfile(BaseModel):
    """Sampling and reasoning configuration for a local llama-swap model profile."""

    model_config = ConfigDict(extra="forbid")

    model: str
    temperature: float = Field(default=1.0, ge=0.0, le=2.0)
    top_p: float = Field(default=1.0, gt=0.0, le=1.0)
    top_k: int = Field(default=0, ge=0)
    min_p: float = Field(default=0.0, ge=0.0, le=1.0)
    repeat_penalty: float = Field(default=1.0, ge=0.0)
    presence_penalty: float = Field(default=0.0, ge=-2.0, le=2.0)
    reasoning_effort: Literal["low", "medium", "high"] | None = None
    enable_thinking: bool | None = None
    display_name: str = ""
    parameter_size: str = ""
    short_label: str = ""
    supports_reasoning_effort: bool = False
    reasoning_efforts: list[Literal["low", "medium", "high"]] = Field(default_factory=list)
    default_reasoning_effort: Literal["low", "medium", "high"] | None = None
    thinking_mode: ThinkingMode = "none"
    thinking_options: list[str] = Field(default_factory=list)
    default_thinking: str | None = None
    context_window: int = Field(default=32768, ge=1024)
    supports_vision: bool = False
    supports_tools: bool = True
    supports_parallel_tool_calls: bool = True
    prompt_tier: PromptTier = "full"
    prompt_family: PromptFamily = "markdown"
    resource_pool: str = "local_gpu"
    hidden_in_selector: bool = False


def default_model_profiles() -> dict[str, ModelProfile]:
    """Return the built-in sampling presets for local llama-swap profiles."""
    return {
        "primary": ModelProfile(
            model="primary",
            temperature=1.0,
            top_p=1.0,
            top_k=0,
            min_p=0.01,
            repeat_penalty=1.0,
            presence_penalty=0.0,
            reasoning_effort="low",
            display_name="GPT-OSS",
            parameter_size="20B",
            short_label="GPT-OSS (20B)",
            supports_reasoning_effort=True,
            reasoning_efforts=["low", "medium", "high"],
            default_reasoning_effort="medium",
            thinking_mode="effort",
            thinking_options=["low", "medium", "high"],
            default_thinking="medium",
            context_window=32768,
            supports_vision=False,
            supports_tools=True,
            supports_parallel_tool_calls=False,
            prompt_tier="full",
            prompt_family="markdown",
            resource_pool="local_gpu",
            hidden_in_selector=False,
        ),
        "primary_deep": ModelProfile(
            model="primary",
            temperature=1.0,
            top_p=1.0,
            top_k=0,
            min_p=0.01,
            repeat_penalty=1.0,
            presence_penalty=0.0,
            reasoning_effort="medium",
            display_name="GPT-OSS",
            parameter_size="20B",
            short_label="GPT-OSS (20B)",
            supports_reasoning_effort=True,
            reasoning_efforts=["low", "medium", "high"],
            default_reasoning_effort="high",
            thinking_mode="effort",
            thinking_options=["low", "medium", "high"],
            default_thinking="high",
            context_window=32768,
            supports_vision=False,
            supports_tools=True,
            supports_parallel_tool_calls=False,
            prompt_tier="full",
            prompt_family="markdown",
            resource_pool="local_gpu",
            hidden_in_selector=True,
        ),
        "fast": ModelProfile(
            model="fast",
            temperature=0.7,
            top_p=0.8,
            top_k=20,
            min_p=0.0,
            repeat_penalty=1.0,
            presence_penalty=1.5,
            enable_thinking=False,
            display_name="Qwen 3.5",
            parameter_size="4B",
            short_label="Qwen 3.5 (4B)",
            supports_reasoning_effort=False,
            reasoning_efforts=[],
            default_reasoning_effort=None,
            thinking_mode="toggle",
            thinking_options=["off", "on"],
            default_thinking="off",
            context_window=32768,
            supports_vision=True,
            supports_tools=True,
            prompt_tier="compact",
            prompt_family="flat",
            hidden_in_selector=False,
        ),
        "vision": ModelProfile(
            model="vision",
            temperature=0.7,
            top_p=0.8,
            top_k=20,
            min_p=0.0,
            repeat_penalty=1.0,
            presence_penalty=1.5,
            enable_thinking=False,
            display_name="Qwen 3.5",
            parameter_size="9B",
            short_label="Qwen 3.5 (9B)",
            supports_reasoning_effort=False,
            reasoning_efforts=[],
            default_reasoning_effort=None,
            thinking_mode="toggle",
            thinking_options=["off", "on"],
            default_thinking="off",
            context_window=65536,
            supports_vision=True,
            supports_tools=True,
            prompt_tier="compact",
            prompt_family="flat",
            hidden_in_selector=False,
        ),
    }


def _is_loopback_hostname(hostname: str) -> bool:
    """Return True if hostname is localhost or a loopback IP literal."""
    normalized = hostname.strip().lower()
    if normalized == "localhost":
        return True
    try:
        return ipaddress.ip_address(normalized).is_loopback
    except ValueError:
        return False


class DaemonConfig(BaseModel):
    """Top-level configuration for the local-first assistant-agent daemon."""

    model_config = ConfigDict(extra="forbid")

    daemon_host: str = "127.0.0.1"
    daemon_port: int = Field(default=8787, ge=1, le=65535)
    ipc_socket_path: Path = Path("runtime/ipc/assistant-agent.sock")
    llm_base_url: str = "http://127.0.0.1:8080/v1"
    db_path: Path = Path("runtime/assistant_agent.db")
    token_path: Path = Path("runtime/daemon.token")
    uploads_dir: Path = Path("runtime/uploads")
    google_credentials_dir: Path = Path("runtime/credentials")
    google_mcp_enabled: bool = False
    github_credentials_dir: Path = Path("runtime/credentials")
    github_mcp_enabled: bool = False
    custom_mcps_path: Path = Path("runtime/custom_mcps.json")
    skills_dir: Path = Path("skills")
    prompts_dir: Path = Path("prompts")
    data_dir: Path = Path("data")
    default_profile: str = "primary"
    model_profiles: dict[str, ModelProfile] = Field(default_factory=default_model_profiles)

    @field_validator("daemon_host")
    @classmethod
    def _validate_daemon_host(cls, value: str) -> str:
        host = value.strip()
        if host not in ALLOWED_DAEMON_HOSTS:
            raise ValueError(
                f"daemon_host must be '127.0.0.1' or '::1' (got {value!r}); "
                "binding to 0.0.0.0 or external interfaces is forbidden"
            )
        return host

    @field_validator("llm_base_url")
    @classmethod
    def _validate_llm_base_url(cls, value: str) -> str:
        parsed = urlparse(value.strip())
        if parsed.scheme not in {"http", "https"}:
            raise ValueError(f"llm_base_url must use http or https scheme (got {value!r})")
        if parsed.username is not None or parsed.password is not None:
            raise ValueError("llm_base_url must not contain embedded credentials")
        if not parsed.hostname or not _is_loopback_hostname(parsed.hostname):
            raise ValueError(
                f"llm_base_url must target a loopback address (got {value!r}); "
                "external or cloud LLM endpoints are forbidden"
            )
        return value.strip()

    @model_validator(mode="after")
    def _validate_default_profile(self) -> DaemonConfig:
        if self.default_profile not in self.model_profiles:
            raise ValueError(
                f"default_profile {self.default_profile!r} is not defined in model_profiles"
            )
        return self

    def get_profile(self, name: str | None = None) -> ModelProfile:
        """Return the named model profile, or the configured default profile."""
        key = self.default_profile if name is None else name
        if key not in self.model_profiles:
            raise KeyError(f"Unknown model profile: {key!r}")
        return self.model_profiles[key]

    def resolve_profile_and_effort(
        self,
        profile_name: str | None = None,
        reasoning_effort: ThinkingLevel | None = None,
        *,
        user_default_reasoning_effort: str | None = None,
    ) -> tuple[ModelProfile, str | None]:
        """Resolve profile (including legacy primary_deep alias) and effective thinking level."""
        key = self.default_profile if profile_name is None else profile_name
        if key == "primary_deep" and "primary" in self.model_profiles:
            primary = self.model_profiles["primary"]
            valid_efforts = set(primary.thinking_options or ["low", "medium", "high"])
            if reasoning_effort in valid_efforts:
                eff: str = reasoning_effort
            elif reasoning_effort == "xhigh" and "high" in valid_efforts:
                eff = "high"
            else:
                eff = "high"
            return (primary, eff)

        profile = self.get_profile(key)
        mode = profile.thinking_mode
        if mode == "none" and profile.supports_reasoning_effort:
            mode = "effort"

        if mode == "effort":
            valid = set(
                profile.thinking_options
                or list(profile.reasoning_efforts)
                or ["low", "medium", "high"]
            )
            if reasoning_effort in valid:
                return (profile, reasoning_effort)
            if reasoning_effort == "xhigh" and "high" in valid:
                return (profile, "high")
            if user_default_reasoning_effort in valid:
                return (profile, user_default_reasoning_effort)
            if user_default_reasoning_effort == "xhigh" and "high" in valid:
                return (profile, "high")
            return (
                profile,
                profile.default_thinking
                or profile.default_reasoning_effort
                or profile.reasoning_effort,
            )

        if mode == "toggle":
            valid = set(profile.thinking_options or ["off", "on"])
            if reasoning_effort in valid:
                return (profile, reasoning_effort)
            fallback = profile.default_thinking or ("on" if profile.enable_thinking else "off")
            return (profile, fallback)

        return (profile, None)
