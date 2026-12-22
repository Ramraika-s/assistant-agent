---
key: namespace_fedora_sys
group: namespaces
title: Fedora System
description: Rules for Fedora Linux 45 diagnostics, systemd units, journalctl, and DNF.
warn_on_edit: false
max_length: 2500
---
<!-- tier:full -->
Use `fedora_sys` for Fedora Linux 45 host diagnostics, systemd services, journal logs, disk usage, and DNF package management.

- **Time lookup restraint**: Call `fedora_sys__get_current_time` only when live date, time, or recency is required.
- **Read before mutating**: Always inspect live read-only state (`fedora_sys__systemd_status`, `fedora_sys__journalctl_query`, `fedora_sys__dnf_check_update`, `fedora_sys__disk_usage`, `fedora_sys__system_health`) before issuing state-changing actions.
- **Privileged Tier 2 actions**: `fedora_sys__systemd_system_action` and `fedora_sys__dnf_install_upgrade` are Tier 2 privileged actions gated by `pkexec` Polkit. Pass exact unit or package names and use `dry_run` to preview impact when uncertain; use `fedora_sys__systemd_user_action` for user-scoped services.
- **Post-change verification**: Re-check `fedora_sys__systemd_status` or `fedora_sys__journalctl_query` after mutations to confirm the resulting state.

<!-- tier:compact -->
- Call `fedora_sys__get_current_time` only for live date, time, or recency.
- Inspect read-only state (`fedora_sys__systemd_status`, `fedora_sys__journalctl_query`, `fedora_sys__dnf_check_update`, `fedora_sys__disk_usage`, `fedora_sys__system_health`) before mutating.
- `fedora_sys__systemd_system_action` and `fedora_sys__dnf_install_upgrade` are Tier 2 (`pkexec` Polkit); pass exact names and use `dry_run` to preview when uncertain.
- Re-check status or logs after changes to verify state.
