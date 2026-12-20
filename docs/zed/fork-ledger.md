# Zed Fork Ledger (Phase 1 Audit)

## 1. Repository & Pin
- **Workspace:** `/home/shivam/Desktop/zed`
- **Remote:** `origin` -> `https://github.com/Ramraika-s/zed.git` (no `upstream` remote added)
- **Pinned stable tag:** `v1.33.0` (detached HEAD)
- **Full commit SHA:** `3b41dc26161f439597e42a189131869c46775d8c`
- **Crate version (`crates/zed/Cargo.toml`):** `1.33.0`
- **Release channel (`crates/zed/RELEASE_CHANNEL`):** `stable`
- **Git hygiene:** `/_assistant_export/` added to `.git/info/exclude`; tracked tree unmodified (`git status --short` is empty).

## 2. Rust Toolchain
- **`rust-toolchain.toml`:**
  - `channel = "1.100.0"`
  - `profile = "minimal"`
  - `components = ["rustfmt", "clippy", "rust-analyzer", "rust-src"]`
  - `targets = ["wasm32-wasip2", "wasm32-unknown-unknown", "x86_64-unknown-linux-musl"]`
- **`rustup show active-toolchain`:** `1.100.0-x86_64-unknown-linux-gnu (overridden by '/home/shivam/Desktop/zed/rust-toolchain.toml')`

## 3. Binary Layout & CLI Lookup
- **CLI binary crate (`crates/cli/Cargo.toml`):** `[[bin]] name = "cli"` (packaged as `dist/bin/zed`).
- **Editor binary crate (`crates/zed/Cargo.toml`):** `[[bin]] name = "zed"` (packaged as `dist/libexec/zed-editor`).
- **Linux CLI lookup (`crates/cli/src/main.rs:873-874`):**
  ```rust
  let possible_locations = ["../libexec/zed-editor", "../lib/zed/zed-editor", "./zed"];
  ```
  Putting the CLI at `_assistant_export/dist/bin/zed` and the editor binary at `_assistant_export/dist/libexec/zed-editor` matches the primary standard lookup path (`../libexec/zed-editor`).
- **IPC socket (`crates/cli/src/main.rs:906-913`):**
  - Uses `user_data_dir` if `--user-data-dir` is passed, otherwise `paths::data_dir()`.
  - Socket filename: `zed-{RELEASE_CHANNEL_NAME}.sock` (`zed-stable.sock` for `stable`).

## 4. Release Channel & Updater Lock
- `crates/zed/RELEASE_CHANNEL` contains `stable`.
- `crates/release_channel/src/lib.rs:201-203`: `ReleaseChannel::poll_for_updates()` returns `!matches!(self, ReleaseChannel::Dev)` (so `true` for `stable`).
- `ZED_UPDATE_EXPLANATION`:
  - `crates/auto_update/src/auto_update.rs:284-286`: `init()` skips polling startup when `option_env!("ZED_UPDATE_EXPLANATION").is_some()` **or** `env::var("ZED_UPDATE_EXPLANATION").is_ok()`.
  - `crates/auto_update/src/auto_update.rs:310-322`: manual `check()` displays the explanation string in a prompt and returns without hitting the network.
  - `crates/cli/build.rs:5-7`: when `ZED_UPDATE_EXPLANATION` is set at build time, emits `cargo:rustc-cfg=feature="no-bundled-uninstall"` to omit `--uninstall`.
- `script/bundle-linux:190-191` confirms the official Linux bundle layout copies the stripped `zed` binary to `libexec/zed-editor`.

## 5. Verified `settings.json` Schema on `v1.33.0`

### `telemetry` (`crates/settings_content/src/settings_content.rs:780-804`, `assets/settings/default.json:1749-1757`)
```json
"telemetry": {
  "diagnostics": false,
  "metrics": false,
  "anthropic_retention": false
}
```
- Defaults: `diagnostics: true`, `metrics: true`, `anthropic_retention: false`.

### `edit_predictions` (`crates/settings_content/src/language.rs:93-174`, `assets/settings/default.json:1985-1989`)
```json
"edit_predictions": {
  "provider": "none",
  "button": false
}
```
- Valid `EditPredictionProvider` values (snake_case): `"none"`, `"copilot"`, `"zed"`, `"codestral"`, `"ollama"`, `"open_ai_compatible_api"`, `"mercury"`.
- Upstream defaults: Rust enum `#[default]` is `Copilot`; `assets/settings/default.json:1989` sets `"provider": "zed"`.
- Legacy `features.edit_prediction_provider` is **no longer** part of `SettingsContent`; it is only migrated by `crates/migrator/src/migrations/m_2026_02_02/settings.rs`.

### `agent_servers` (`crates/settings_content/src/agent.rs:813,882-941`)
```json
"agent_servers": {
  "<agent-id>": {
    "type": "custom",
    "command": "/path/to/acp-binary",
    "args": ["--stdio"],
    "env": {},
    "default_mode": null,
    "default_config_options": {},
    "favorite_config_option_values": {}
  }
}
```
- `CustomAgentServerSettings::Custom` uses serde tag `"type": "custom"` and `#[serde(rename = "command")] path: PathBuf`.
- **`disable_ai` MUST remain `false` (or omitted):**
  - `crates/agent_settings/src/agent_settings.rs:271`: `self.enabled && !DisableAiSettings::get_global(cx).disable_ai`.
  - `crates/zed/src/zed.rs:827-840` and `crates/agent_ui/src/agent_ui.rs:863-943` disable/hide the Agent Panel when `disable_ai: true`.

### Auto-update, Extensions, & Binary Downloads
- `auto_update`: `bool` (default `true` in `assets/settings/default.json:1764`). Set `false`.
- `auto_install_extensions`: `HashMap<Arc<str>, bool>` (default `{ "html": true }` in `assets/settings/default.json:2419-2421`). Override with `{ "html": false }`.
- `auto_update_extensions`: `HashMap<Arc<str>, bool>` (`crates/settings_content/src/extension.rs:21`). **Caveat:** `ExtensionSettings::should_auto_update` (`crates/extension_host/src/extension_settings.rs:31-36`) uses `.copied().unwrap_or(true)`, so an empty map still auto-updates installed extensions!
- `suggest_extensions`: `bool` (default `true` in `assets/settings/default.json:2423`). Set `false`.
- `enable_language_server`: `bool` (default `true` in `assets/settings/default.json:1457`).
- `lsp.<server>.binary`: `{ "path", "arguments", "env", "ignore_system_version" }` (`crates/settings_content/src/project.rs:274-317`).
- `node`: `{ "path", "npm_path", "ignore_system_version" }` (`crates/settings_content/src/project.rs:1044-1051`).
- `experimental.permissions.management`: `"automatic" | "ask" | "never"` (`crates/settings_content/src/settings_content.rs:41-59,177-184`).
- **`allow_binary_download` is NOT a `settings.json` key.** It only exists as an internal Rust struct field (`crates/lsp/src/lsp.rs:107`, `crates/node_runtime/src/node_runtime.rs:42` with TODO comments at lines 390 and 402; hardcoded `true` in e.g. `crates/languages/src/vtsls.rs:562,593` and `node_runtime.rs:81`).

### Title Bar Sign-In / Banner Controls (`crates/settings_content/src/title_bar.rs:120-144`, `assets/settings/default.json:639-645`)
- `title_bar.show_onboarding_banner`: default `true`
- `title_bar.show_user_menu`: default `true`
- `title_bar.show_sign_in`: default `true`

## 6. `--user-data-dir` Isolation Analysis (`crates/paths/src/paths.rs`)
- Calling `paths::set_custom_data_dir(dir)` (triggered in both `crates/cli/src/main.rs:482-485` and `crates/zed/src/main.rs:275-283`) overrides:
  - `data_dir()` -> `<dir>` (lines 144-167): covers `db/`, `logs/`, `extensions/`, `languages/`, `debug_adapters/`, `external_agents/`, `hang_traces/`, `prompts/`, `prompt_overrides/`, `copilot/`, `prettier/`, `remote_servers/`, `server_state/`.
  - `config_dir()` -> `<dir>/config` (lines 122-141): covers `settings.json`, `keymap.json`, `tasks.json`, `debug.json`, `AGENTS.md`, `themes/`, `snippets/`.
- **Does NOT override:**
  - `state_dir()` (lines 169-190): still reads `FLATPAK_XDG_STATE_HOME` / `XDG_STATE_HOME` (`dirs::state_dir().join("zed")`).
  - `temp_dir()` (lines 193-219): still reads `FLATPAK_XDG_CACHE_HOME` / `XDG_CACHE_HOME` (`dirs::cache_dir().join("zed")`). Used for `zed-crash-handler-{pid}` (`crates/zed/src/main.rs:428`) and initialized in `init_paths()` (`crates/zed/src/main.rs:2121`).
- **Launcher wrapper requirement:** To guarantee zero reads/writes against `~/.config/zed`, `~/.local/share/zed`, `~/.cache/zed`, or `~/.local/state/zed`, the wrapper script **MUST** export all four XDG variables (`XDG_CONFIG_HOME`, `XDG_DATA_HOME`, `XDG_CACHE_HOME`, `XDG_STATE_HOME`).
  - **Path nesting note:** `--user-data-dir <dir>` maps `config_dir()` to `<dir>/config`, whereas omitting `--user-data-dir` with `XDG_CONFIG_HOME=<base>` maps `config_dir()` to `<base>/zed`. Keep config placement consistent in the launcher wrapper.

## 7. Exact Phase 2 Patch Targets (Option A)

### A. Telemetry / Crash Reporting / Metrics
- **Event macro & queue:** `crates/telemetry/src/telemetry.rs` (`send_event`, `init`, `TELEMETRY_QUEUE`).
- **Telemetry client & HTTP POST:** `crates/client/src/telemetry.rs`:
  - `Telemetry::start` (line 385)
  - `Telemetry::metrics_enabled` / `diagnostics_enabled` (lines 400, 404)
  - `Telemetry::set_authenticated_user_info` (line 408)
  - `Telemetry::report_event` (line 573)
  - `Telemetry::build_request` (line 644 — POSTs to `/telemetry/events`)
  - `Telemetry::flush_events_inner` / `flush_events` (lines 667, 719)
  - `MINIDUMP_ENDPOINT` (line 93) and `should_install_crash_handler` (line 99)
  - Note: **No Snowflake/Amplitude/Segment/Mixpanel/PostHog client exists in runtime `crates/`** on `v1.33.0` (`amplitude_key` only appears in `crates/docs_preprocessor/src/main.rs`). Crash dumps use Sentry-compatible multipart form fields (`sentry[user][*]`, `sentry[tags][*]`, `sentry[contexts][*]`).
- **Crash handler & hang/minidump uploads:**
  - `crates/zed/src/main.rs:400-435` (`crashes::init` call) and line 591 (`telemetry.start`)
  - `crates/zed/src/main.rs:651` (`reliability::init`)
  - `crates/zed/src/reliability.rs:32-95` (`init`: `hang_detection::start`, `upload_build_timings`, `upload_previous_minidumps`, remote `GetCrashFiles`), lines 259-445 (`upload_previous_minidumps`, `upload_minidump` with Sentry form fields)
  - `crates/zed/src/reliability/hang_detection.rs:77` (`HangTelemetry::new(startup, telemetry::send_event).start(cx)`)
  - `crates/crashes/src/crashes.rs` (`SENTRY_USER_ID`, `set_user_info`)

### B. Sign-In / Zed Cloud Account / Upsell Prompts & Banners
- **Title bar controls:** `crates/title_bar/src/title_bar.rs:375-425,1215-1228` (`banner`, `render_sign_in_button`), `crates/title_bar/src/onboarding_banner.rs`, `crates/title_bar/src/plan_chip.rs`.
- **First-launch onboarding & trial upsell:**
  - `crates/zed/src/zed/open_listener.rs:892-897` (calls `show_onboarding_view` when `FIRST_OPEN` is unset and no paths are passed)
  - `crates/onboarding/src/onboarding.rs:183,281` (`show_onboarding_view`, `handle_sign_in`)
  - `crates/onboarding/src/basics_page.rs:251,290,608-668` (telemetry checkboxes, "Start Free Trial" button, sign-in click handler)
- **Zed Cloud URLs:** `crates/client/src/zed_urls.rs` (account/trial/upgrade URL builders).
- **Default title bar settings:** `assets/settings/default.json:639-645` (`show_onboarding_banner`, `show_user_menu`, `show_sign_in`).

### C. Default Cloud Edit Predictions, Auto-Update, & Extension Auto-Install/Update
- **Default edit prediction provider:**
  - `assets/settings/default.json:1989` (`"provider": "zed"`)
  - `crates/settings_content/src/language.rs:93-97` (`EditPredictionProvider` `#[default] Copilot` -> consider `None`)
- **Auto-updater:**
  - `crates/auto_update/src/auto_update.rs:266-342` (`init`, `check`)
  - `crates/zed/src/main.rs:648,650` (`auto_update::init`, `auto_update_ui::init`)
  - Build with `ZED_UPDATE_EXPLANATION` set (and pass at runtime if desired).
  - `assets/settings/default.json:1764` (`"auto_update": true`).
- **Extension background downloads / checks:**
  - `crates/extension_host/src/extension_host.rs:463-469` (unconditionally spawns `auto_install_extensions(cx)` and `check_for_updates(cx)` on startup)
  - `crates/extension_host/src/extension_host.rs:686-731` (`fetch_extensions_with_update_available` calls `fetch_extensions_from_api("/extensions/updates", ...)` even when `extension_ids` is empty!)
  - `crates/extension_host/src/extension_host.rs:745-775` (`auto_install_extensions`)
  - `crates/extension_host/src/extension_settings.rs:24-36` (`should_auto_install` and `should_auto_update` both default to `.unwrap_or(true)`)
  - `assets/settings/default.json:2419-2423` (`"auto_install_extensions": { "html": true }`, `"suggest_extensions": true`).

### D. Confirmed UNTOUCHED Components (Agent Panel & External ACP Stdio)
Phase 2 patches MUST leave these 100% untouched:
- **Agent Panel UI:** `crates/agent_ui/src/agent_panel.rs` (`pub struct AgentPanel`, `impl Panel for AgentPanel` at lines 1225, 5113)
- **Custom Agent Server integration:** `crates/agent_servers/src/custom.rs` (`CustomAgentServer`, `impl AgentServer for CustomAgentServer`)
- **ACP connection layer:** `crates/agent_servers/src/acp.rs` (`pub async fn connect` at line 137) and `crates/agent_servers/src/acp/v1.rs`, `crates/agent_servers/src/acp/v2.rs`
- **ACP stdio subprocess spawning:** `crates/agent_servers/src/acp/transport.rs` (`pub(super) fn spawn_stdio` at line 52)

## 8. Patch Queue & Checksums (Phase 2)
- **Branch:** `local-hardened-v1.33.0` (3 commits on top of `v1.33.0` / `3b41dc26161f439597e42a189131869c46775d8c`)
- **Clean replay:** `git am --3way _assistant_export/patches/zed/*.patch` onto detached `v1.33.0` succeeded with zero conflicts and zero fuzz.
- **Compile check:** `ZED_UPDATE_EXPLANATION="Managed locally in assistant-agent/zed" cargo check -p cli -p zed` exited `0` (dev profile, `7m 54s`). Note: `zed` emitted 20 non-fatal `unused`/`dead_code` warnings for suppressed telemetry/reliability/onboarding code paths (kept intentionally intact to minimize diff size and rebase risk).
- **`Cargo.lock` diff:** empty.
- **ACP / Agent Panel diff:** empty (`crates/agent_ui/src/agent_panel.rs`, `crates/agent_servers/src/custom.rs`, `crates/agent_servers/src/acp.rs`, `crates/agent_servers/src/acp/transport.rs`).
- **`disable_ai` check:** only untouched context line `"disable_ai": false` appears in patch `0003`.

| Patch File | Commit | Summary | Diffstat | SHA-256 |
|---|---|---|---|---|
| `0001-Suppress-telemetry-and-crash-reporting.patch` | `e12c918d6c` | Suppress telemetry and crash reporting | 5 files changed, 26 insertions(+), 174 deletions(-) | `7b1bccc88a75fc8b5f959a62806f7fea5cde3d2d5585ded7150cc0f0e9866fb5` |
| `0002-Hide-sign-in-and-cloud-upsells.patch` | `78ae0089e5` | Hide sign-in and cloud upsells | 3 files changed, 15 insertions(+), 38 deletions(-) | `e1ab9fb7dd4cf3989dfb70e42c08c116c58351cac9fdd870d626ab2357a46aed` |
| `0003-Disable-cloud-predictions-autoupdate-and-silent-down.patch` | `acf3e03951` | Disable cloud predictions, autoupdate, and silent downloads | 5 files changed, 16 insertions(+), 17 deletions(-) | `8d45e32207bfe87a49dae75ab3ea18dca3ae14c0b0d05f65ffc13356248619c9` |
| `0004-Disable-eager-localhost-model-provider-probes.patch` | `ec81b6fb16` | Disable eager localhost model provider probes (+ `agent.rs:429-430`) | 4 files changed, 6 insertions(+), 10 deletions(-) | `abda19b5a6da95206bd520e39ddfb20062e2f37e15f28a620ec20b228ba7a1ae` |
| `0005-Disable-startup-remote-ACP-registry-fetch.patch` | `0b3a8bf490` | Disable startup remote ACP registry fetch (`agent_registry_store.rs:150-154`) | 1 file changed, 1 insertion(+), 5 deletions(-) | `f810c2fe74bc99be018306366300fad241c03a15f61fd1607fef266558cdd514` |

- **Combined diffstat (`v1.33.0..HEAD`):** 15 files changed, 64 insertions(+), 244 deletions(-)
- **`README.md` diff:** empty (root `README.md` matches `v1.33.0` byte-for-byte).
- **Matching patch notes:** `_assistant_export/docs/zed/patches/000{1,2,3,4,5}-*.md`

## 9. Cargo Audit
<!-- CARGO_AUDIT_START -->
- **Status:** completed (`exit=1`, report: `_assistant_export/build-reports/cargo-audit.json`)
- **Vulnerabilities:** 39
- **Warnings:** 46

| Advisory | Crate | Version | Patched |
|---|---|---|---|
| `RUSTSEC-2026-0533` | `ammonia` | `4.1.8` | `>=4.2.5, >=4.1.9, <4.2.0, >=3.3.5, <4.0.0` |
| `RUSTSEC-2026-0258` | `h2` | `0.3.27` | `>=0.4.16` |
| `RUSTSEC-2026-0459` | `libsqlite3-sys` | `0.30.1` | `>=0.39.0` |
| `RUSTSEC-2026-0194` | `quick-xml` | `0.30.0` | `>=0.41.0` |
| `RUSTSEC-2026-0195` | `quick-xml` | `0.30.0` | `>=0.41.0` |
| `RUSTSEC-2026-0194` | `quick-xml` | `0.37.5` | `>=0.41.0` |
| `RUSTSEC-2026-0195` | `quick-xml` | `0.37.5` | `>=0.41.0` |
| `RUSTSEC-2026-0194` | `quick-xml` | `0.39.3` | `>=0.41.0` |
| `RUSTSEC-2026-0195` | `quick-xml` | `0.39.3` | `>=0.41.0` |
| `RUSTSEC-2026-0523` | `quinn-proto` | `0.11.18` | `>=0.11.19` |
| `RUSTSEC-2026-0524` | `quinn-proto` | `0.11.18` | `>=0.11.19` |
| `RUSTSEC-2026-0538` | `quinn-udp` | `0.5.14` | `>=0.5.16, <0.6.0, >=0.6.3` |
| `RUSTSEC-2023-0071` | `rsa` | `0.9.10` | `>=0.10.0` |
| `RUSTSEC-2026-0649` | `serde_json` | `1.0.154` | `>=1.0.157` |
| `RUSTSEC-2026-0650` | `serde_json` | `1.0.154` | `>=1.0.157` |
| `RUSTSEC-2026-0659` | `serde_json` | `1.0.154` | `>=1.0.156` |
| `RUSTSEC-2026-0633` | `wasmtime` | `48.0.10` | `>=36.0.24, <37.0.0, >=48.0.11, <49.0.0, >=50.0.4, <51.0.0, >=51.0.1` |
| `RUSTSEC-2026-0634` | `wasmtime` | `48.0.10` | `>=36.0.24, <37.0.0, >=48.0.11, <49.0.0, >=50.0.4, <51.0.0, >=51.0.1` |
| `RUSTSEC-2026-0635` | `wasmtime` | `48.0.10` | `>=48.0.11, <49.0.0, >=50.0.4` |
| `RUSTSEC-2026-0636` | `wasmtime` | `48.0.10` | `>=48.0.11, <49.0.0, >=50.0.4, <51.0.0, >=51.0.1` |
| `RUSTSEC-2026-0637` | `wasmtime` | `48.0.10` | `>=36.0.24, <37.0.0, >=48.0.11, <49.0.0, >=50.0.4, <51.0.0, >=51.0.1` |
| `RUSTSEC-2026-0638` | `wasmtime` | `48.0.10` | `>=36.0.24, <37.0.0, >=48.0.11, <49.0.0, >=50.0.4, <51.0.0, >=51.0.1` |
| `RUSTSEC-2026-0639` | `wasmtime` | `48.0.10` | `>=36.0.24, <37.0.0, >=48.0.11, <49.0.0, >=50.0.4, <51.0.0, >=51.0.1` |
| `RUSTSEC-2026-0640` | `wasmtime` | `48.0.10` | `>=36.0.24, <37.0.0, >=48.0.11, <49.0.0, >=50.0.4, <51.0.0, >=51.0.1` |
| `RUSTSEC-2026-0641` | `wasmtime` | `48.0.10` | `>=48.0.11, <49.0.0, >=50.0.4, <51.0.0, >=51.0.1` |
| `RUSTSEC-2026-0642` | `wasmtime` | `48.0.10` | `>=36.0.24, <37.0.0, >=48.0.11, <49.0.0, >=50.0.4, <51.0.0, >=51.0.1` |
| `RUSTSEC-2026-0643` | `wasmtime` | `48.0.10` | `>=48.0.11, <49.0.0, >=50.0.4, <51.0.0, >=51.0.1` |
| `RUSTSEC-2026-0646` | `wasmtime` | `48.0.10` | `>=36.0.24, <37.0.0, >=48.0.11, <49.0.0, >=50.0.4, <51.0.0, >=51.0.1` |
| `RUSTSEC-2026-0647` | `wasmtime` | `48.0.10` | `>=48.0.11, <49.0.0, >=50.0.4` |
| `RUSTSEC-2026-0648` | `wasmtime` | `48.0.10` | `>=36.0.24, <37.0.0, >=48.0.11, <49.0.0, >=50.0.4, <51.0.0, >=51.0.1` |
| `RUSTSEC-2026-0691` | `wasmtime` | `48.0.10` | `>=36.0.25, <37.0.0, >=48.0.12, <49.0.0, >=50.0.5, <51.0.0, >=51.0.2` |
| `RUSTSEC-2026-0692` | `wasmtime` | `48.0.10` | `>=48.0.12, <49.0.0, >=50.0.5, <51.0.0, >=51.0.2` |
| `RUSTSEC-2026-0693` | `wasmtime` | `48.0.10` | `>=36.0.25, <37.0.0, >=48.0.12, <49.0.0, >=50.0.5, <51.0.0, >=51.0.2` |
| `RUSTSEC-2026-0420` | `wasmtime-wasi` | `48.0.7` | `>=48.0.8, <49.0.0, >=49.0.5, <50.0.0, >=50.0.1` |
| `RUSTSEC-2026-0587` | `wasmtime-wasi` | `48.0.7` | `>=36.0.22, <37.0.0, >=48.0.10, <49.0.0, >=49.0.7, <50.0.0, >=50.0.3` |
| `RUSTSEC-2026-0391` | `zstd` | `0.13.3` | `^0.13.4, >=0.14.3` |
| `RUSTSEC-2026-0398` | `zstd-safe` | `7.3.0` | `^7.4.0, >=8.2.0` |
| `RUSTSEC-2026-0403` | `zstd-safe` | `7.3.0` | `^7.4.0, >=8.2.0` |
| `RUSTSEC-2026-0410` | `zstd-sys` | `2.0.16+zstd.1.5.7` | `>=2.1.2` |

| Kind | Advisory | Crate | Version |
|---|---|---|---|
| `unmaintained` | `RUSTSEC-2025-0052` | `async-std` | `1.13.2` |
| `unmaintained` | `RUSTSEC-2025-0141` | `bincode` | `1.3.3` |
| `unmaintained` | `RUSTSEC-2026-0543` | `chrono` | `0.4.42` |
| `unmaintained` | `RUSTSEC-2026-0105` | `core2` | `0.4.0` |
| `unmaintained` | `RUSTSEC-2026-0542` | `humantime` | `2.3.0` |
| `unmaintained` | `RUSTSEC-2024-0384` | `instant` | `0.1.13` |
| `unmaintained` | `RUSTSEC-2024-0436` | `paste` | `1.0.15` |
| `unmaintained` | `RUSTSEC-2026-0441` | `pin-utils` | `0.1.0` |
| `unmaintained` | `RUSTSEC-2024-0370` | `proc-macro-error` | `1.0.4` |
| `unmaintained` | `RUSTSEC-2025-0134` | `rustls-pemfile` | `1.0.4` |
| `unmaintained` | `RUSTSEC-2025-0134` | `rustls-pemfile` | `2.2.0` |
| `unmaintained` | `RUSTSEC-2026-0058` | `tokio-io` | `0.1.13` |
| `unmaintained` | `RUSTSEC-2026-0192` | `ttf-parser` | `0.25.1` |
| `unmaintained` | `RUSTSEC-2024-0449` | `unsafe-libyaml` | `0.2.11` |
| `unmaintained` | `RUSTSEC-2026-0371` | `zbus_names` | `4.3.2` |
| `unmaintained` | `RUSTSEC-2026-0370` | `zvariant` | `5.11.0` |
| `unmaintained` | `RUSTSEC-2026-0372` | `zvariant_derive` | `5.11.0` |
| `unsound` | `RUSTSEC-2026-0574` | `heapless` | `0.9.2` |
| `unsound` | `RUSTSEC-2026-0575` | `heapless` | `0.9.2` |
| `unsound` | `RUSTSEC-2026-0576` | `heapless` | `0.9.2` |
| `unsound` | `RUSTSEC-2026-0577` | `heapless` | `0.9.2` |
| `unsound` | `RUSTSEC-2026-0578` | `heapless` | `0.9.2` |
| `unsound` | `RUSTSEC-2026-0579` | `heapless` | `0.9.2` |
| `unsound` | `RUSTSEC-2026-0580` | `heapless` | `0.9.2` |
| `unsound` | `RUSTSEC-2026-0581` | `heapless` | `0.9.2` |
| `unsound` | `RUSTSEC-2026-0582` | `heapless` | `0.9.2` |
| `unsound` | `RUSTSEC-2026-0253` | `lru` | `0.16.4` |
| `unsound` | `RUSTSEC-2026-0395` | `zstd-safe` | `7.3.0` |
| `unsound` | `RUSTSEC-2026-0396` | `zstd-safe` | `7.3.0` |
| `unsound` | `RUSTSEC-2026-0397` | `zstd-safe` | `7.3.0` |
| `unsound` | `RUSTSEC-2026-0399` | `zstd-safe` | `7.3.0` |
| `unsound` | `RUSTSEC-2026-0400` | `zstd-safe` | `7.3.0` |
| `unsound` | `RUSTSEC-2026-0401` | `zstd-safe` | `7.3.0` |
| `unsound` | `RUSTSEC-2026-0402` | `zstd-safe` | `7.3.0` |
| `unsound` | `RUSTSEC-2026-0404` | `zstd-safe` | `7.3.0` |
| `unsound` | `RUSTSEC-2026-0405` | `zstd-safe` | `7.3.0` |
| `unsound` | `RUSTSEC-2026-0406` | `zstd-safe` | `7.3.0` |
| `yanked` | `n/a` | `chacha20` | `0.10.1` |
| `yanked` | `n/a` | `core2` | `0.4.0` |
| `yanked` | `n/a` | `ecdsa` | `0.17.0` |
| `yanked` | `n/a` | `pin-project-lite` | `0.2.16` |
| `yanked` | `n/a` | `serde` | `1.0.229` |
| `yanked` | `n/a` | `serde_core` | `1.0.229` |
| `yanked` | `n/a` | `serde_derive` | `1.0.229` |
| `yanked` | `n/a` | `spin` | `0.9.8` |
| `yanked` | `n/a` | `spin` | `0.10.0` |
<!-- CARGO_AUDIT_END -->

## 10. Build Metadata
<!-- BUILD_METADATA_START -->
- **Tag / base commit:** `v1.33.0` (`3b41dc26161f439597e42a189131869c46775d8c`)
- **Release version:** `1.33.0`
- **Branch HEAD:** `local-hardened-v1.33.0` (`0b3a8bf49018e7dc1587a7bcfb6911bd16ea5f53`)
- **Built at (UTC):** `2026-12-20T03:32:38Z`
- **Linker:** `mold`
- **RUSTFLAGS:** `-C link-arg=-fuse-ld=mold`
- **Jobs:** `12`
- **Build duration:** `10m 19s` (619s)
- **RELEASE_CHANNEL:** `stable` (`6` bytes, no trailing newline)
- **ZED_UPDATE_EXPLANATION:** `Managed locally in assistant-agent/zed`
- **Stripped:** `true` (`llvm-objcopy --strip-unneeded` on staged copies only)
- **Staged CLI (`_assistant_export/dist/bin/zed`):** `3140112` bytes, SHA-256 `6c6c6701321bb85cae44ab2e5a71294f04774488ccb0ca7edd7e09e10dcf3ac9`
- **Staged Editor (`_assistant_export/dist/libexec/zed-editor`):** `341777600` bytes, SHA-256 `ff96e1e23194759d2a4dd1ae94352b3065fc540720dbe79fa24232a1dcd7a660`
<!-- BUILD_METADATA_END -->

## 11. Phase 4.3 Final Verification Audit (`verify-zed.sh` on `wayland-1`) — ALL GATES PASS
- **Host isolation check:** Real host `~/.config/zed` and `~/.local/share/zed` read-only snapshots before and after testing were **100% UNCHANGED**.
- **Empirical `--user-data-dir` isolation probe (fake `$HOME`, all `XDG_*` unset):**
  - `FAKE_HOME/.config/zed`: **untouched**
  - `FAKE_HOME/.local/share/zed`: **untouched**
  - `FAKE_HOME/.local/state/zed`: **untouched**
  - `FAKE_HOME/.cache/zed`: **CREATED (1 entry)** — empirically confirms `paths::temp_dir()` ignores `CUSTOM_DATA_DIR`. Launcher wrapper **MUST** export `XDG_CACHE_HOME` (alongside `XDG_CONFIG_HOME`, `XDG_DATA_HOME`, `XDG_STATE_HOME` and `--user-data-dir`).
- **Gate summary:**
  - **Gate A (Binary & Metadata Integrity):** **`PASS`** (`--version` prints `Zed 1.33.0 0b3a8bf49018e7dc1587a7bcfb6911bd16ea5f53  – /home/shivam/Desktop/zed/_assistant_export/dist/libexec/zed-editor`, stripped x86-64 ELF, `ALL_SHARED_LIBS_RESOLVED`, SHA-256s match `MANIFEST.json`, `ZED_UPDATE_EXPLANATION` embedded).
  - **Gate B (`--user-data-dir` & Host XDG Isolation):** **`PASS`**
  - **Gate C (CLI Flag Preservation Matrix):** All 7 flags (`--version`, `--user-data-dir`, `--diff`, `--new`, `--existing`, `--reuse`, `path:line:col`) **`PASS`**.
  - **Gate D1 (Zero `AF_INET`/`AF_INET6` egress under `strace`):** **`PASS`** — progression across phases: `34` -> `14` -> `2` -> **`0`**:
    - `af_inet_socket_calls: 0`
    - `af_inet_connect_or_send_attempts: 0`
    - `af_inet_successful_connect_or_send: 0`
    - `dns_port_53_attempts: 0`
    - Distinct `AF_UNIX` socket paths: `/run/user/1000/bus`, `/run/user/1000/wayland-1`, `<tmp_user_data>/zed-stable.sock`, `/var/run/dbus/system_bus_socket`.
  - **Gate D3 (Hardware Vulkan GPU inside `bwrap`):** **`PASS`** — `Using GPU: GpuSpecs { is_software_emulated: false, device_name: "AMD Radeon 780M Graphics (RADV PHOENIX)", driver_name: "radv", driver_info: "Mesa 26.2.8" }`.
  - **Gate D2 (ACP Unix-Socket Bridge Probe in `bwrap --unshare-net`):** **`PASS`** (`{"unix_echo_ok": true, "tcp_blocked": true, "tcp_err": "111:Connection refused"}`).
  - **Gate E (`VERIFIED.sha256`):** **`PASS`** — written at `_assistant_export/dist/VERIFIED.sha256` and verified via `sha256sum -c`:
    - `bin/zed`: `6c6c6701321bb85cae44ab2e5a71294f04774488ccb0ca7edd7e09e10dcf3ac9` (`OK`)
    - `libexec/zed-editor`: `ff96e1e23194759d2a4dd1ae94352b3065fc540720dbe79fa24232a1dcd7a660` (`OK`)
    - `MANIFEST.json`: `04702ab0689b541d7bfa3c278c7780c6a899e72f6372686cf89281b75b7dd404` (`OK`)
- **Full `strace` report:** `_assistant_export/build-reports/egress-audit.log`


