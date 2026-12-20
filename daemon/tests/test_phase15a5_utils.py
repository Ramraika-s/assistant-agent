"""Hermetic unit tests for shared utilities introduced in Task 15A.5."""

from __future__ import annotations

import json
import stat
from datetime import datetime
from pathlib import Path

import pytest

from assistant_agent.utils import (
    atomic_write_bytes,
    atomic_write_json,
    atomic_write_text,
    classify_model_id,
    is_cloud_model_id,
    is_web_llm_model_id,
    parse_cloud_model_id,
    parse_web_llm_site,
    utc_now_iso,
)


def test_atomic_write_json_permissions_and_failure_safety(tmp_path: Path) -> None:
    target = tmp_path / "secure" / "config.json"
    atomic_write_json(
        target,
        {"b": 2, "a": 1},
        dir_mode=0o700,
        file_mode=0o600,
        indent=2,
        sort_keys=True,
    )

    assert target.is_file()
    assert stat.S_IMODE(target.parent.stat().st_mode) == 0o700
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    raw = target.read_text(encoding="utf-8")
    assert raw == '{\n  "a": 1,\n  "b": 2\n}\n'
    assert json.loads(raw) == {"a": 1, "b": 2}

    # Serialization error must leave existing file untouched and leave zero temp files.
    with pytest.raises(TypeError):
        atomic_write_json(target, {"bad": object()}, file_mode=0o600)

    assert target.read_text(encoding="utf-8") == raw
    leftover = [p.name for p in target.parent.iterdir() if p.name != target.name]
    assert leftover == []


def test_atomic_write_bytes_and_text_preserve_mode(tmp_path: Path) -> None:
    target = tmp_path / "item.bin"
    atomic_write_bytes(target, b"first", file_mode=0o640)
    assert stat.S_IMODE(target.stat().st_mode) == 0o640

    atomic_write_bytes(target, b"second", preserve_mode=True)
    assert target.read_bytes() == b"second"
    assert stat.S_IMODE(target.stat().st_mode) == 0o640

    txt_target = tmp_path / "note.md"
    atomic_write_text(txt_target, "hello\n", file_mode=0o600)
    assert txt_target.read_text(encoding="utf-8") == "hello\n"
    assert stat.S_IMODE(txt_target.stat().st_mode) == 0o600


def test_utc_now_iso_formats() -> None:
    iso_default = utc_now_iso()
    assert iso_default.endswith("+00:00")
    parsed_default = datetime.fromisoformat(iso_default)
    assert parsed_default.tzinfo is not None

    iso_z = utc_now_iso(z_suffix=True, timespec="seconds")
    assert iso_z.endswith("Z")
    assert "." not in iso_z
    parsed_z = datetime.fromisoformat(iso_z)
    assert parsed_z.tzinfo is not None


def test_model_id_helpers_cover_all_canonical_forms() -> None:
    assert is_cloud_model_id("cloud:openrouter:openai/gpt-4o-mini") is True
    assert is_cloud_model_id("  cloud:nvidia_nim:nemotron-3  ") is True
    assert is_cloud_model_id("primary") is False
    assert is_cloud_model_id(None) is False

    assert parse_cloud_model_id("cloud:openrouter:openai/gpt-4o-mini") == (
        "openrouter",
        "openai/gpt-4o-mini",
    )
    assert parse_cloud_model_id("cloud:incomplete") is None
    assert parse_cloud_model_id("cloud::model") is None
    assert parse_cloud_model_id("primary") is None

    assert is_web_llm_model_id("web_llm") is True
    assert is_web_llm_model_id("web_llm:gemini") is True
    assert is_web_llm_model_id("  web_llm:chatgpt ") is True
    assert is_web_llm_model_id("web_llm_other") is False
    assert is_web_llm_model_id(None) is False

    assert parse_web_llm_site("web_llm:Gemini") == "gemini"
    assert parse_web_llm_site("web_llm:chatgpt") == "chatgpt"
    assert parse_web_llm_site("web_llm") is None
    assert parse_web_llm_site("web_llm:   ") is None
    assert parse_web_llm_site("primary") is None

    assert classify_model_id("cloud:openrouter:gpt-4o") == "cloud"
    assert classify_model_id("web_llm:gemini") == "web_llm"
    assert classify_model_id("web_llm") == "web_llm"
    assert classify_model_id("primary") == "local"
    assert classify_model_id(None) == "local"
