"""Atomic JSON-backed orchestrator execution mode & dynamic sub-agent model pool store."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from assistant_agent.utils import atomic_write_json

ExecutionMode = Literal["individual", "orchestrator"]


class OrchestratorPolicyConfig(BaseModel):
    """Persisted orchestrator defaults and custom sub-agent model pool."""

    model_config = ConfigDict(extra="forbid")

    default_execution_mode: ExecutionMode = "individual"
    custom_subagent_models_enabled: bool = False
    subagent_model_pool: list[str] = Field(default_factory=list)

    @field_validator("subagent_model_pool")
    @classmethod
    def _clean_pool(cls, value: list[str]) -> list[str]:
        cleaned: list[str] = []
        seen: set[str] = set()
        for raw in value:
            item = raw.strip()
            if item and item not in seen:
                seen.add(item)
                cleaned.append(item)
        return cleaned


class OrchestratorPolicyStore:
    """Thread-safe atomic JSON store at runtime/orchestrator_policy.json."""

    def __init__(
        self,
        policy_path: Path | str | None = None,
        *,
        runtime_dir: Path | str | None = None,
    ) -> None:
        if policy_path is not None:
            self.path = Path(policy_path).resolve(strict=False)
        elif runtime_dir is not None:
            self.path = (Path(runtime_dir) / "orchestrator_policy.json").resolve(strict=False)
        else:
            self.path = Path("runtime/orchestrator_policy.json").resolve(strict=False)
        self._lock = threading.RLock()
        self._config = self._load_or_init()

    def _load_or_init(self) -> OrchestratorPolicyConfig:
        with self._lock:
            if not self.path.exists():
                cfg = OrchestratorPolicyConfig()
                atomic_write_json(
                    self.path,
                    cfg.model_dump(mode="json"),
                    file_mode=0o600,
                    indent=2,
                    sort_keys=True,
                )
                return cfg
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            return OrchestratorPolicyConfig.model_validate(raw)

    def get(self) -> OrchestratorPolicyConfig:
        """Return a copy of the persisted orchestrator policy."""
        with self._lock:
            return self._config.model_copy(deep=True)

    def update(self, **changes: Any) -> OrchestratorPolicyConfig:
        """Atomically update orchestrator policy fields."""
        with self._lock:
            merged = {**self._config.model_dump(mode="python"), **changes}
            updated = OrchestratorPolicyConfig.model_validate(merged)
            atomic_write_json(
                self.path,
                updated.model_dump(mode="json"),
                file_mode=0o600,
                indent=2,
                sort_keys=True,
            )
            self._config = updated
            return updated.model_copy(deep=True)
