---
name: fedora-ops
description: Fedora Linux 45 and KDE Plasma 6 (Wayland) diagnostics, systemd --user inspection, and safe dnf5/journalctl workflows.
tags:
  - fedora
  - kde
  - systemd
  - diagnostics
enabled: true
argument_hint: "<service, package, or host issue>"
---

# Fedora 45 & KDE Plasma 6 Operator Guide

Use this skill when diagnosing Fedora Linux 45 host health, `systemd --user` services, `journalctl` logs, `dnf5` updates, or KDE Plasma 6 Wayland state.

## Read-Only First (Tier 0)
1. Start with read-only inspection tools before proposing any state change:
   - `fedora_sys.system_health` for RAM, load, battery, and network overview.
   - `fedora_sys.systemd_status` for unit state and recent status lines.
   - `fedora_sys.journalctl_query` for bounded error/warning logs.
   - `fedora_sys.dnf_check_update` for available package updates.
   - `kde_wayland.display_and_session_info` or `kde_wayland.audio_status` for Wayland/PipeWire state.
2. Never suggest X11 utilities (`xdotool`, `xclip`, `xsel`, `xrandr`) or disabling SELinux (`setenforce 0`).

## State Changes & Privileged Actions (Tier 1 / Tier 2)
- User service restarts (`fedora_sys.systemd_user_action`) are Tier 1 and require explicit dry-run approval.
- System services (`fedora_sys.systemd_system_action`) and package installs/upgrades (`fedora_sys.dnf_install_upgrade`) are Tier 2 and require explicit approval plus `pkexec` (Polkit). Never suggest passwordless `sudo`.
- Present exact findings, relevant log lines, and the minimal next action concisely.
