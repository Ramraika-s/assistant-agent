# 0002 — Hide sign-in and cloud upsells

- **Patch file:** `_assistant_export/patches/zed/0002-Hide-sign-in-and-cloud-upsells.patch`
- **Base tag:** `v1.33.0` (`3b41dc26161f439597e42a189131869c46775d8c`)

## Purpose & Security Rationale
Hides Zed Cloud sign-in buttons, onboarding banners, and user account menu chrome by default, skips the first-launch Zed Cloud onboarding / Pro Trial page (opening an empty local editor instead), and suppresses automatic credential sign-in on startup.

## Exact Files & Symbols Modified
- `assets/settings/default.json`: Set `title_bar.show_onboarding_banner`, `title_bar.show_user_menu`, and `title_bar.show_sign_in` defaults to `false`.
- `crates/zed/src/main.rs`:
  - `authenticate`: returns `Ok(())` immediately without calling `client.sign_in_with_optional_connect(...)`.
  - Removed the `FIRST_OPEN` branch calling `show_onboarding_view(app_state, cx)` so first launch opens a normal local workspace/editor.
  - Removed now-unused `use onboarding::{FIRST_OPEN, show_onboarding_view};`.
- `crates/zed/src/zed/open_listener.rs`:
  - When launched via CLI with no paths, skips `FIRST_OPEN` / `show_onboarding_view` and opens an empty local editor window directly.
  - Removed now-unused `KeyValueStore`, `FIRST_OPEN`, and `show_onboarding_view` imports.

## Rebase Risk & Conflict Resolution
- **Low risk.**
  - `title_bar` defaults in `assets/settings/default.json` are stable.
  - If `crates/zed/src/main.rs` or `crates/zed/src/zed/open_listener.rs` refactors startup window creation, keep the `show_onboarding_view` branch bypassed so first launch goes straight to `workspace::open_new` + `Editor::new_file`.

## Verification
- Does **not** set `disable_ai: true`.
- Local editor menus, Agent Panel (`crates/agent_ui/src/agent_panel.rs`), and external ACP `"agent_servers"` (`"type": "custom"`) remain 100% untouched and visible.
- `git am --3way` applies cleanly onto `0001`.
