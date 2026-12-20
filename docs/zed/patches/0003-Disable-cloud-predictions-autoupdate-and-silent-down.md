# 0003 — Disable cloud predictions, autoupdate, and silent downloads

- **Patch file:** `_assistant_export/patches/zed/0003-Disable-cloud-predictions-autoupdate-and-silent-down.patch`
- **Base tag:** `v1.33.0` (`3b41dc26161f439597e42a189131869c46775d8c`)

## Purpose & Security Rationale
Eliminates implicit cloud edit prediction requests (Zed AI / GitHub Copilot), disables background auto-update polling even if `ZED_UPDATE_EXPLANATION` is omitted at runtime, disables default extension auto-installation/suggestions, and fixes the silent startup extension update check discovered during the Phase 1 audit (`/extensions/updates` fired even with an empty `auto_update_extensions` map).

## Exact Files & Symbols Modified
- `assets/settings/default.json`:
  - `auto_update`: `false` (was `true`)
  - `edit_predictions.button`: `false` (was `true`)
  - `edit_predictions.provider`: `"none"` (was `"zed"`)
  - `auto_install_extensions`: `{}` (was `{ "html": true }`)
  - `suggest_extensions`: `false` (was `true`)
- `crates/settings_content/src/language.rs`: Moved `#[default]` on `EditPredictionProvider` from `Copilot` to `None`.
- `crates/extension_host/src/extension_settings.rs`: Changed both `ExtensionSettings::should_auto_install` and `ExtensionSettings::should_auto_update` fallbacks from `.unwrap_or(true)` to `.unwrap_or(false)`.
- `crates/extension_host/src/extension_host.rs`:
  - Removed startup calls to `auto_install_extensions(cx)` and `check_for_updates(cx)` after `initial_index_load.await`.
  - `fetch_extensions_with_update_available`: returns `Task::ready(Ok(Vec::new()))` immediately when `extension_ids.is_empty()` instead of querying `/extensions/updates`.
- `crates/auto_update/src/auto_update.rs`:
  - `init`: forces `let poll_for_updates = false;` defensively while keeping `check()`'s `ZED_UPDATE_EXPLANATION` prompt behavior intact.

## Rebase Risk & Conflict Resolution
- **Low risk.**
  - All five files have small, self-contained edits.
  - If `crates/extension_host/src/extension_host.rs` changes startup task sequencing, ensure neither `auto_install_extensions` nor `check_for_updates` runs automatically on startup, and keep the early return when `extension_ids.is_empty()`.
  - If `crates/settings_content/src/language.rs` adds/reorders `EditPredictionProvider` variants, keep `#[default]` on `None`.

## Verification
- Local system-PATH LSP discovery (`lsp.<server>.binary`) and `enable_language_server` are unaffected.
- `AgentRegistryStore` does not fetch unauthenticated at startup for `"type": "custom"` ACP servers.
- No Agent Panel or ACP files are modified.
- `git am --3way` applies cleanly onto `0002`.
