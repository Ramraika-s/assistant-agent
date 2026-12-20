# 0001 — Suppress telemetry and crash reporting

- **Patch file:** `_assistant_export/patches/zed/0001-Suppress-telemetry-and-crash-reporting.patch`
- **Base tag:** `v1.33.0` (`3b41dc26161f439597e42a189131869c46775d8c`)

## Purpose & Security Rationale
Eliminates outbound telemetry event flushes (`/telemetry/events`), Sentry-compatible crash minidump uploads, remote `GetCrashFiles` requests, staff build-timing uploads, and crash handler spawning — even on a bare launch with no user `settings.json` or if a user config accidentally enables `telemetry.*`.

## Exact Files & Symbols Modified
- `assets/settings/default.json`: Set `telemetry.diagnostics` and `telemetry.metrics` defaults to `false`.
- `crates/settings_content/src/settings_content.rs`: Set `TelemetrySettingsContent::default()` `diagnostics` and `metrics` to `Some(false)`.
- `crates/client/src/telemetry.rs`:
  - `should_install_crash_handler`: always returns `false`.
  - `Telemetry::metrics_enabled` / `Telemetry::diagnostics_enabled`: always return `false`.
  - `Telemetry::report_event`: logs at `trace` level only and returns without queueing or scheduling flush timers.
  - `Telemetry::flush_events_inner`: clears in-memory queue/task and returns `Ok(())` without calling `http_client.send`.
- `crates/zed/src/reliability.rs`:
  - `init`: keeps local memory-usage logging and project tracking; removes `hang_detection::start`, `upload_build_timings`, `upload_previous_minidumps`, and remote `GetCrashFiles` upload tasks.
  - `upload_previous_minidumps` & `upload_minidump`: early-return `Ok(())` so no minidump files are read or transmitted.
- `crates/zed/src/main.rs`: Forces `let should_install_crash_handler = false;` so `crashes::init` is never spawned.

All public struct and method signatures remain intact.

## Rebase Risk & Conflict Resolution
- **Low–Medium risk.**
  - `assets/settings/default.json` and `crates/settings_content/src/settings_content.rs` rarely change around `telemetry`.
  - If `crates/client/src/telemetry.rs` changes inside `report_event` or `flush_events_inner`, re-apply the minimal no-op return bodies while preserving any new method parameters.
  - If `crates/zed/src/reliability.rs::init` adds new background upload hooks, keep only `start_memory_usage_logging` and weak project registration.

## Verification
- `git am --3way` applies cleanly onto pristine `v1.33.0`.
- `cargo check -p cli -p zed` verifies compilation with public signatures preserved.
- No Agent Panel or ACP files are touched (`crates/agent_ui/src/agent_panel.rs`, `crates/agent_servers/src/{custom.rs,acp.rs,acp/transport.rs}`).
