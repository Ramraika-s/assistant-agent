"""Enforced-Key Merge synchronization for isolated Zed settings.json."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

from assistant_agent.coding.policy_store import _atomic_write_json

# Top-level keys whose entire value is force-overwritten from the template (download locks & flags).
_FULL_OVERRIDE_KEYS: frozenset[str] = frozenset(
    {
        "auto_update",
        "auto_install_extensions",
        "auto_update_extensions",
        "suggest_extensions",
    }
)

# Top-level dict sections whose keys present in the template are force-enforced recursively,
# while preserving unrelated personal user keys inside those sections.
_MERGED_ENFORCED_SECTIONS: tuple[str, ...] = (
    "telemetry",
    "edit_predictions",
    "session",
    "title_bar",
    "node",
    "experimental",
)

# Top-level UI/layout keys applied ONLY when missing (fill-if-missing defaults),
# so existing configs pick up dark theme & dock layout while preserving user edits.
_DEFAULT_SCALAR_KEYS: tuple[str, ...] = (
    "icon_theme",
    "buffer_font_size",
    "ui_font_size",
    "buffer_line_height",
)

_DEFAULT_DICT_SECTIONS: tuple[str, ...] = (
    "theme",
    "project_panel",
    "agent",
    "tabs",
)


def _deep_merge_enforced(template_val: dict[str, Any], existing_val: Any) -> dict[str, Any]:
    base = copy.deepcopy(existing_val) if isinstance(existing_val, dict) else {}
    for key, t_item in template_val.items():
        if isinstance(t_item, dict):
            base[key] = _deep_merge_enforced(t_item, base.get(key))
        else:
            base[key] = copy.deepcopy(t_item)
    return base


def _deep_fill_missing(
    template_val: dict[str, Any], existing_val: dict[str, Any]
) -> dict[str, Any]:
    base = copy.deepcopy(existing_val)
    for key, t_item in template_val.items():
        if key not in base:
            base[key] = copy.deepcopy(t_item)
        elif isinstance(t_item, dict) and isinstance(base[key], dict):
            base[key] = _deep_fill_missing(t_item, base[key])
    return base


def _deep_keys_match(template_val: dict[str, Any], target_val: Any) -> bool:
    if not isinstance(target_val, dict):
        return False
    for key, t_item in template_val.items():
        if isinstance(t_item, dict):
            if not _deep_keys_match(t_item, target_val.get(key)):
                return False
        elif target_val.get(key) != t_item:
            return False
    return True


def _merge_enforced(template: dict[str, Any], existing: dict[str, Any]) -> dict[str, Any]:
    """Return a new dict preserving user keys while force-enforcing template security keys."""
    merged = copy.deepcopy(existing)

    # Full-override keys (never retain user-injected entries).
    for key in _FULL_OVERRIDE_KEYS:
        if key in template:
            merged[key] = copy.deepcopy(template[key])

    # Section merges: enforce every security/privacy/UI/permission key from template while
    # preserving unrelated personal user preferences.
    for section in _MERGED_ENFORCED_SECTIONS:
        t_sec = template.get(section)
        if isinstance(t_sec, dict):
            merged[section] = _deep_merge_enforced(t_sec, merged.get(section))

    # Fill-if-missing UI/theme/layout defaults (preserve user customization once set).
    for key in _DEFAULT_SCALAR_KEYS:
        if key in template and key not in merged:
            merged[key] = copy.deepcopy(template[key])

    for section in _DEFAULT_DICT_SECTIONS:
        t_sec = template.get(section)
        if not isinstance(t_sec, dict):
            continue
        if section not in merged:
            merged[section] = copy.deepcopy(t_sec)
        elif isinstance(merged[section], dict):
            merged[section] = _deep_fill_missing(t_sec, merged[section])

    # agent_servers: force-overwrite "Assistant Agent" while keeping any other user servers.
    if isinstance(template.get("agent_servers"), dict):
        servers = merged.get("agent_servers")
        base_servers = copy.deepcopy(servers) if isinstance(servers, dict) else {}
        for server_name, server_cfg in template["agent_servers"].items():
            base_servers[server_name] = copy.deepcopy(server_cfg)
        merged["agent_servers"] = base_servers

    # Ensure disable_ai is never injected by template or left enabled if not desired.
    if merged.get("disable_ai") is True:
        merged.pop("disable_ai", None)

    return merged


def _enforced_keys_match(template: dict[str, Any], target: dict[str, Any]) -> bool:
    """Return True iff target satisfies every enforced key from template."""
    if target.get("disable_ai") is True:
        return False

    for key in _FULL_OVERRIDE_KEYS:
        if key in template and target.get(key) != template[key]:
            return False

    for section in _MERGED_ENFORCED_SECTIONS:
        t_sec = template.get(section)
        if isinstance(t_sec, dict) and not _deep_keys_match(t_sec, target.get(section)):
            return False

    t_servers = template.get("agent_servers")
    if isinstance(t_servers, dict):
        cur_servers = target.get("agent_servers")
        if not isinstance(cur_servers, dict):
            return False
        for server_name, server_cfg in t_servers.items():
            if cur_servers.get(server_name) != server_cfg:
                return False

    return True


class ZedConfigSync:
    """Synchronizes tracked config/zed/settings.json into runtime/zed-data/config/settings.json."""

    def __init__(
        self,
        *,
        template_path: Path | str = Path("config/zed/settings.json"),
        target_path: Path | str = Path("runtime/zed-data/config/settings.json"),
    ) -> None:
        self.template_path = Path(template_path)
        self.target_path = Path(target_path)

    def load_template(self) -> dict[str, Any]:
        raw = json.loads(self.template_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError(f"Zed template must be a JSON object: {self.template_path}")
        return raw

    def sync(self) -> dict[str, Any]:
        """Perform Enforced-Key Merge from template into target atomically."""
        template = self.load_template()
        existing: dict[str, Any] = {}
        if self.target_path.exists():
            try:
                loaded = json.loads(self.target_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    existing = loaded
            except (OSError, json.JSONDecodeError):
                existing = {}
        merged = _merge_enforced(template, existing)
        _atomic_write_json(self.target_path, merged, mode=0o600)
        return merged

    def reset_to_template(self) -> dict[str, Any]:
        """Atomically overwrite target settings.json with the exact template defaults."""
        template = self.load_template()
        _atomic_write_json(self.target_path, template, mode=0o600)
        return copy.deepcopy(template)

    def status(self) -> dict[str, Any]:
        """Return sync health diagnostics for CodingDoctor."""
        template_exists = self.template_path.is_file()
        target_exists = self.target_path.is_file()
        if not template_exists:
            return {
                "ok": False,
                "synced": False,
                "template_path": str(self.template_path),
                "target_path": str(self.target_path),
                "reason": "template missing",
            }
        if not target_exists:
            return {
                "ok": False,
                "synced": False,
                "template_path": str(self.template_path),
                "target_path": str(self.target_path),
                "reason": "target settings.json not synced yet",
            }
        try:
            template = self.load_template()
            target = json.loads(self.target_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            return {
                "ok": False,
                "synced": False,
                "template_path": str(self.template_path),
                "target_path": str(self.target_path),
                "reason": str(exc),
            }
        in_sync = isinstance(target, dict) and _enforced_keys_match(template, target)
        return {
            "ok": in_sync,
            "synced": in_sync,
            "template_path": str(self.template_path),
            "target_path": str(self.target_path),
            "reason": None if in_sync else "enforced keys drifted from template",
        }
