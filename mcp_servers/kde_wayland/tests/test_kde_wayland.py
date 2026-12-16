"""Hermetic unit, mocked-subprocess, and safe read-only smoke tests for mcp_kde_wayland."""

from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from mcp_kde_wayland import tools, validators


def test_validation_rejects_bad_audio_inputs() -> None:
    for bad_vol in (-1, 101, 150, None, True, False, "50"):
        with pytest.raises(ValueError):
            tools.audio_set_control("set_volume", target="sink", volume_percent=bad_vol)  # type: ignore[arg-type]

    for bad_action in ("boost", "mute", "", "set-volume"):
        with pytest.raises(ValueError):
            tools.audio_set_control(bad_action)  # type: ignore[arg-type]

    for bad_target in ("mic", "speaker", "@DEFAULT_AUDIO_SINK@"):
        with pytest.raises(ValueError):
            tools.audio_set_control("toggle_mute", target=bad_target)  # type: ignore[arg-type]

    for bad_muted in (None, 1, 0, "true"):
        with pytest.raises(ValueError):
            tools.audio_set_control("set_mute", target="sink", muted=bad_muted)  # type: ignore[arg-type]


def test_validation_rejects_bad_screenshot_and_power_inputs(tmp_path: Path) -> None:
    for bad_mode in ("region", "window", ""):
        with pytest.raises(ValueError):
            tools.screenshot_capture(mode=bad_mode, screenshots_dir=tmp_path)  # type: ignore[arg-type]

    for bad_delay in (-1, 11, 60, True, False, "2"):
        with pytest.raises(ValueError):
            tools.screenshot_capture(delay_seconds=bad_delay, screenshots_dir=tmp_path)  # type: ignore[arg-type]

    with pytest.raises(ValueError):
        validators.validate_screenshot_output_path(tmp_path / ".." / "escape.png", tmp_path)
    with pytest.raises(ValueError):
        validators.validate_screenshot_output_path(tmp_path / "sub" / "nested.png", tmp_path)
    with pytest.raises(ValueError):
        validators.validate_screenshot_output_path(tmp_path / "shot.jpg", tmp_path)

    for bad_profile in ("turbo", "powersave", "", "balanced;id"):
        with pytest.raises(ValueError):
            tools.power_profile_set(bad_profile)  # type: ignore[arg-type]


def test_validation_notify_and_clipboard_write_bounds() -> None:
    for bad_title in ("", "   ", "a" * 121, "hi\x00there"):
        with pytest.raises(ValueError):
            tools.desktop_notify(bad_title, "ok body")

    for bad_body in ("", "   ", "b" * 501, "body\x00evil"):
        with pytest.raises(ValueError):
            tools.desktop_notify("ok title", bad_body)

    with pytest.raises(ValueError):
        tools.desktop_notify("ok", "body", urgency="urgent")  # type: ignore[arg-type]

    assert validators.validate_notify_timeout_ms(200) == 1000
    assert validators.validate_notify_timeout_ms(99999) == 15000
    with pytest.raises(ValueError):
        validators.validate_notify_timeout_ms(True)  # type: ignore[arg-type]

    for bad_text in ("", "c" * 16001, "secret\x00leak"):
        with pytest.raises(ValueError):
            tools.clipboard_write(bad_text)


def test_dry_run_never_invokes_subprocess(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    def _forbid(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError(f"subprocess must not be called on dry_run=True: {args} {kwargs}")

    monkeypatch.setattr(subprocess, "run", _forbid)
    monkeypatch.setattr(subprocess, "Popen", _forbid)

    clip_read = tools.clipboard_read(dry_run=True)
    assert clip_read["ok"] is True
    assert clip_read["dry_run"] is True
    assert clip_read["requires_approval"] is True
    assert "text" not in clip_read
    assert clip_read["argv"] == ["wl-paste", "--no-newline"]

    clip_write = tools.clipboard_write("super secret token value", dry_run=True)
    assert clip_write["ok"] is True
    assert clip_write["dry_run"] is True
    assert clip_write["requires_approval"] is True
    assert clip_write["char_length"] == len("super secret token value")
    assert clip_write["byte_length"] == len(b"super secret token value")

    shot = tools.screenshot_capture(
        mode="fullscreen",
        delay_seconds=3,
        dry_run=True,
        screenshots_dir=tmp_path / "shots",
    )
    assert shot["ok"] is True
    assert shot["dry_run"] is True
    assert shot["delay_ms"] == 3000
    assert Path(shot["path"]).parent == (tmp_path / "shots").resolve()
    assert "--fullscreen" in shot["argv"]
    assert "--delay" in shot["argv"]
    assert "3000" in shot["argv"]
    assert not (tmp_path / "shots").exists()

    audio = tools.audio_set_control("set_volume", target="sink", volume_percent=40, dry_run=True)
    assert audio["ok"] is True
    assert audio["dry_run"] is True
    assert audio["argv"] == ["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", "40%"]

    power = tools.power_profile_set("balanced", dry_run=True)
    assert power["ok"] is True
    assert power["dry_run"] is True
    assert power["argv"] == ["powerprofilesctl", "set", "balanced"]


def test_clipboard_write_uses_devnull_to_prevent_wayland_fd_hang(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorded: dict[str, Any] = {}

    def _fake_run(argv: list[str], **kwargs: Any) -> SimpleNamespace:
        recorded["argv"] = argv
        recorded["kwargs"] = kwargs
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", _fake_run)
    res = tools.clipboard_write("hello wayland", dry_run=False)

    assert res["ok"] is True
    assert res["dry_run"] is False
    assert recorded["argv"] == ["wl-copy"]
    assert recorded["kwargs"]["shell"] is False
    assert recorded["kwargs"]["input"] == "hello wayland"
    assert recorded["kwargs"]["stdout"] is subprocess.DEVNULL
    assert recorded["kwargs"]["stderr"] is subprocess.DEVNULL
    assert "capture_output" not in recorded["kwargs"]


def test_clipboard_read_handles_normal_empty_and_truncation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _fake_normal(argv: list[str], **kwargs: Any) -> SimpleNamespace:
        assert argv == ["wl-paste", "--no-newline"]
        assert kwargs["shell"] is False
        return SimpleNamespace(returncode=0, stdout="copied text", stderr="")

    monkeypatch.setattr(subprocess, "run", _fake_normal)
    res_ok = tools.clipboard_read(dry_run=False)
    assert res_ok["ok"] is True
    assert res_ok["empty"] is False
    assert res_ok["text"] == "copied text"
    assert res_ok["byte_length"] == len(b"copied text")
    assert res_ok["truncated"] is False

    def _fake_empty(argv: list[str], **kwargs: Any) -> SimpleNamespace:
        return SimpleNamespace(returncode=1, stdout="", stderr="Nothing is copied\n")

    monkeypatch.setattr(subprocess, "run", _fake_empty)
    res_empty = tools.clipboard_read(dry_run=False)
    assert res_empty["ok"] is True
    assert res_empty["empty"] is True
    assert res_empty["text"] == ""
    assert res_empty["byte_length"] == 0

    big_text = "x" * 9500

    def _fake_big(argv: list[str], **kwargs: Any) -> SimpleNamespace:
        return SimpleNamespace(returncode=0, stdout=big_text, stderr="")

    monkeypatch.setattr(subprocess, "run", _fake_big)
    res_big = tools.clipboard_read(dry_run=False)
    assert res_big["ok"] is True
    assert res_big["truncated"] is True
    assert res_big["char_length"] == 9500
    assert res_big["byte_length"] == 9500
    assert len(res_big["text"]) == validators.MAX_OUTPUT_CHARS
    assert res_big["text"].endswith("... [truncated]")


def test_screenshot_capture_executes_plasma6_flags_and_verifies_png(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    shots_dir = tmp_path / "screenshots"
    captured_argv: list[str] = []

    def _fake_spectacle(argv: list[str], **kwargs: Any) -> SimpleNamespace:
        captured_argv[:] = argv
        assert kwargs["shell"] is False
        out_idx = argv.index("--output") + 1
        out_path = Path(argv[out_idx])
        out_path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 64)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", _fake_spectacle)
    res = tools.screenshot_capture(
        mode="active_window",
        delay_seconds=2,
        dry_run=False,
        screenshots_dir=shots_dir,
    )

    assert res["ok"] is True
    assert res["dry_run"] is False
    assert res["size_bytes"] == 72
    out_file = Path(res["path"])
    assert out_file.parent == shots_dir.resolve()
    assert out_file.name.startswith("shot_") and out_file.suffix == ".png"
    assert (shots_dir.stat().st_mode & 0o777) == 0o700
    assert captured_argv[:4] == ["spectacle", "--background", "--nonotify", "--activewindow"]
    assert "--delay" in captured_argv
    assert captured_argv[captured_argv.index("--delay") + 1] == "2000"


def test_audio_status_and_set_control_mocked(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    def _fake_wpctl(argv: list[str], **kwargs: Any) -> SimpleNamespace:
        calls.append(argv)
        if argv == ["wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"]:
            return SimpleNamespace(returncode=0, stdout="Volume: 0.45\n", stderr="")
        if argv == ["wpctl", "get-volume", "@DEFAULT_AUDIO_SOURCE@"]:
            return SimpleNamespace(returncode=0, stdout="Volume: 0.45 [MUTED]\n", stderr="")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", _fake_wpctl)
    status = tools.audio_status()
    assert status["ok"] is True
    assert status["sink"]["volume_percent"] == 45
    assert status["sink"]["muted"] is False
    assert status["source"]["volume_percent"] == 45
    assert status["source"]["muted"] is True

    res_vol = tools.audio_set_control("set_volume", target="sink", volume_percent=60, dry_run=False)
    assert res_vol["ok"] is True
    assert calls[2] == ["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", "60%"]

    res_toggle = tools.audio_set_control("toggle_mute", target="source", dry_run=False)
    assert res_toggle["ok"] is True
    assert ["wpctl", "set-mute", "@DEFAULT_AUDIO_SOURCE@", "toggle"] in calls

    res_mute = tools.audio_set_control("set_mute", target="sink", muted=True, dry_run=False)
    assert res_mute["ok"] is True
    assert ["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "1"] in calls


def test_desktop_notify_power_profile_and_display_info_mocked(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    ps_dir = tmp_path / "power_supply"
    ac_dir = ps_dir / "AC"
    bat_dir = ps_dir / "BAT0"
    ac_dir.mkdir(parents=True)
    bat_dir.mkdir(parents=True)
    (ac_dir / "type").write_text("Mains\n", encoding="utf-8")
    (ac_dir / "online").write_text("1\n", encoding="utf-8")
    (bat_dir / "type").write_text("Battery\n", encoding="utf-8")
    (bat_dir / "status").write_text("Charging\n", encoding="utf-8")
    (bat_dir / "capacity").write_text("82\n", encoding="utf-8")

    long_kscreen = "\x1b[32mOutput: 1 eDP-1 enabled\x1b[0m\n" + ("mode-line\n" * 1200)

    def _fake_run(argv: list[str], **kwargs: Any) -> SimpleNamespace:
        assert kwargs["shell"] is False
        if argv[0] == "notify-send":
            assert "--" in argv
            dash_idx = argv.index("--")
            assert argv[dash_idx + 1] == "-leading-dash"
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        if argv == ["powerprofilesctl", "set", "performance"]:
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        if argv == ["powerprofilesctl", "get"]:
            return SimpleNamespace(returncode=0, stdout="performance\n", stderr="")
        if argv == ["kscreen-doctor", "-o"]:
            return SimpleNamespace(returncode=0, stdout=long_kscreen, stderr="")
        return SimpleNamespace(returncode=1, stdout="", stderr="unexpected")

    monkeypatch.setattr(subprocess, "run", _fake_run)

    notif = tools.desktop_notify("-leading-dash", "body text", urgency="critical", timeout_ms=500)
    assert notif["ok"] is True
    assert notif["timeout_ms"] == 1000
    assert "--urgency=critical" in notif["argv"]

    pwr = tools.power_profile_set("performance", dry_run=False)
    assert pwr["ok"] is True
    assert pwr["active_profile"] == "performance"

    info = tools.display_and_session_info(power_supply_dir=ps_dir)
    assert info["ok"] is True
    assert info["power_profile"]["active_profile"] == "performance"
    assert info["power_supply"]["ac_online"] is True
    assert info["power_supply"]["batteries"] == [
        {"name": "BAT0", "status": "Charging", "capacity": 82}
    ]
    assert info["displays"]["available"] is True
    assert info["displays"]["outputs"] == ["Output: 1 eDP-1 enabled"]
    assert "\x1b[" not in info["displays"]["raw_output"]
    assert info["displays"]["truncated"] is True
    assert len(info["displays"]["raw_output"]) <= validators.MAX_OUTPUT_CHARS
    assert info["displays"]["raw_output"].endswith("... [truncated]")


def test_live_readonly_smoke_fedora_host() -> None:
    """Safe live read-only smoke test: never mutates state or fails on sandboxed sockets."""
    audio = tools.audio_status()
    assert isinstance(audio, dict)
    assert "sink" in audio and "source" in audio
    assert isinstance(audio["sink"]["available"], bool)
    assert isinstance(audio["source"]["available"], bool)

    info = tools.display_and_session_info()
    assert info["ok"] is True
    assert "session" in info
    assert "power_profile" in info
    assert "power_supply" in info
    assert "displays" in info
