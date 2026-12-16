"""Strict deterministic input validators and output helpers for kde_wayland."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Literal

MAX_OUTPUT_CHARS = 8000
TRUNCATION_MARKER = "\n... [truncated]"

MAX_NOTIFY_TITLE_CHARS = 120
MAX_NOTIFY_BODY_CHARS = 500
MIN_NOTIFY_TIMEOUT_MS = 1000
MAX_NOTIFY_TIMEOUT_MS = 15000

MAX_CLIPBOARD_WRITE_CHARS = 16000
MAX_SCREENSHOT_DELAY_SECONDS = 10

NOTIFY_URGENCIES = frozenset({"low", "normal", "critical"})
SCREENSHOT_MODES = frozenset({"active_window", "fullscreen"})
AUDIO_ACTIONS = frozenset({"set_volume", "toggle_mute", "set_mute"})
AUDIO_TARGETS = frozenset({"sink", "source"})
POWER_PROFILES = frozenset({"power-saver", "balanced", "performance"})

_ANSI_CSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")


def truncate_output(text: str, max_chars: int = MAX_OUTPUT_CHARS) -> tuple[str, bool]:
    """Truncate text cleanly to max_chars with a clear marker when exceeded."""
    if len(text) <= max_chars:
        return text, False
    keep = max(0, max_chars - len(TRUNCATION_MARKER))
    return text[:keep] + TRUNCATION_MARKER, True


def strip_ansi(text: str) -> str:
    """Remove ANSI CSI escape sequences from CLI output."""
    return _ANSI_CSI_RE.sub("", text)


def validate_notify_title(title: str) -> str:
    """Validate desktop notification title (1..120 chars, non-blank, no null bytes)."""
    if not isinstance(title, str):
        raise ValueError("title must be a string")
    if "\x00" in title:
        raise ValueError("title must not contain null bytes")
    if not title.strip() or len(title) > MAX_NOTIFY_TITLE_CHARS:
        raise ValueError(f"title must be 1..{MAX_NOTIFY_TITLE_CHARS} non-whitespace characters")
    return title


def validate_notify_body(body: str) -> str:
    """Validate desktop notification body (1..500 chars, non-blank, no null bytes)."""
    if not isinstance(body, str):
        raise ValueError("body must be a string")
    if "\x00" in body:
        raise ValueError("body must not contain null bytes")
    if not body.strip() or len(body) > MAX_NOTIFY_BODY_CHARS:
        raise ValueError(f"body must be 1..{MAX_NOTIFY_BODY_CHARS} non-whitespace characters")
    return body


def validate_notify_urgency(urgency: str) -> Literal["low", "normal", "critical"]:
    """Validate desktop notification urgency level."""
    if not isinstance(urgency, str) or urgency not in NOTIFY_URGENCIES:
        raise ValueError(f"Invalid urgency {urgency!r}: expected 'low', 'normal', or 'critical'")
    return urgency  # type: ignore[return-value]


def validate_notify_timeout_ms(timeout_ms: int) -> int:
    """Validate and clamp notification expire-time to [1000, 15000] ms."""
    if isinstance(timeout_ms, bool) or not isinstance(timeout_ms, int):
        raise ValueError("timeout_ms must be an integer")
    return max(MIN_NOTIFY_TIMEOUT_MS, min(MAX_NOTIFY_TIMEOUT_MS, timeout_ms))


def validate_clipboard_text(text: str) -> str:
    """Validate clipboard_write text (1..16,000 chars, no null bytes)."""
    if not isinstance(text, str):
        raise ValueError("text must be a string")
    if "\x00" in text:
        raise ValueError("text must not contain null bytes")
    if len(text) < 1 or len(text) > MAX_CLIPBOARD_WRITE_CHARS:
        raise ValueError(f"text must be 1..{MAX_CLIPBOARD_WRITE_CHARS} characters")
    return text


def validate_screenshot_mode(mode: str) -> Literal["active_window", "fullscreen"]:
    """Validate screenshot capture mode."""
    if not isinstance(mode, str) or mode not in SCREENSHOT_MODES:
        raise ValueError(f"Invalid mode {mode!r}: expected 'active_window' or 'fullscreen'")
    return mode  # type: ignore[return-value]


def validate_screenshot_delay_seconds(delay_seconds: int) -> int:
    """Validate screenshot delay in integer seconds [0, 10]."""
    if isinstance(delay_seconds, bool) or not isinstance(delay_seconds, int):
        raise ValueError("delay_seconds must be an integer")
    if not (0 <= delay_seconds <= MAX_SCREENSHOT_DELAY_SECONDS):
        raise ValueError(
            f"delay_seconds must be between 0 and {MAX_SCREENSHOT_DELAY_SECONDS} "
            f"(got {delay_seconds})"
        )
    return delay_seconds


def validate_screenshot_output_path(output_path: Path, screenshots_dir: Path) -> Path:
    """Ensure screenshot output path stays strictly inside screenshots_dir and ends in .png."""
    if ".." in output_path.parts:
        raise ValueError("screenshot output path must not contain '..' segments")
    resolved_dir = screenshots_dir.resolve(strict=False)
    resolved_out = output_path.resolve(strict=False)
    if not resolved_out.is_relative_to(resolved_dir) or resolved_out.parent != resolved_dir:
        raise ValueError(
            f"screenshot output path {str(resolved_out)!r} escapes {str(resolved_dir)!r}"
        )
    if resolved_out.suffix != ".png":
        raise ValueError("screenshot output path must have .png suffix")
    return resolved_out


def validate_audio_action(action: str) -> Literal["set_volume", "toggle_mute", "set_mute"]:
    """Validate PipeWire audio control action."""
    if not isinstance(action, str) or action not in AUDIO_ACTIONS:
        raise ValueError(
            f"Invalid audio action {action!r}: expected 'set_volume', 'toggle_mute', or 'set_mute'"
        )
    return action  # type: ignore[return-value]


def validate_audio_target(target: str) -> Literal["sink", "source"]:
    """Validate PipeWire audio target ('sink' or 'source')."""
    if not isinstance(target, str) or target not in AUDIO_TARGETS:
        raise ValueError(f"Invalid audio target {target!r}: expected 'sink' or 'source'")
    return target  # type: ignore[return-value]


def validate_volume_percent(volume_percent: int | None) -> int:
    """Validate volume percentage is an integer in [0, 100] (never >100%)."""
    if (
        volume_percent is None
        or isinstance(volume_percent, bool)
        or not isinstance(volume_percent, int)
    ):
        raise ValueError("volume_percent must be an integer between 0 and 100")
    if not (0 <= volume_percent <= 100):
        raise ValueError(f"volume_percent must be between 0 and 100 (got {volume_percent})")
    return volume_percent


def validate_muted_flag(muted: bool | None) -> bool:
    """Validate muted flag is strictly a boolean."""
    if not isinstance(muted, bool):
        raise ValueError("muted must be a boolean")
    return muted


def validate_power_profile(
    profile: str,
) -> Literal["power-saver", "balanced", "performance"]:
    """Validate power-profiles-daemon profile name."""
    if not isinstance(profile, str) or profile not in POWER_PROFILES:
        raise ValueError(
            f"Invalid power profile {profile!r}: "
            "expected 'power-saver', 'balanced', or 'performance'"
        )
    return profile  # type: ignore[return-value]
