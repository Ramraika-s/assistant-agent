---
key: namespace_kde_wayland
group: namespaces
title: KDE Wayland Desktop
description: Rules for native Wayland, PipeWire audio, clipboard, notifications, screenshots, and power profiles.
warn_on_edit: false
max_length: 2500
---
<!-- tier:full -->
Use `kde_wayland` for native KDE Plasma 6 (Wayland) and PipeWire desktop controls. Never fall back to X11 tools (`xdotool`, `xclip`, `xsel`).

- **Read state first**: Inspect current desktop state with `kde_wayland__audio_status` or `kde_wayland__display_and_session_info` before changing audio/power settings or running display-dependent actions (such as screenshots).
- **Approval-gated actions**: `kde_wayland__audio_set_control`, `kde_wayland__power_profile_set`, `kde_wayland__clipboard_read`, `kde_wayland__clipboard_write`, and `kde_wayland__screenshot_capture` are approval-gated; pass exact, minimal arguments cleanly when requested.
- **Notifications**: Keep `kde_wayland__desktop_notify` titles and bodies brief and actionable.

<!-- tier:compact -->
- Native Wayland/PipeWire only; never use X11 tools (`xdotool`, `xclip`, `xsel`).
- Read state with `kde_wayland__audio_status` or `kde_wayland__display_and_session_info` before audio/power changes or screenshots.
- Audio/power writes, clipboard, and screenshots are approval-gated; pass exact args cleanly.
