# 0004 — Disable eager localhost model provider probes

- **Patch file:** `_assistant_export/patches/zed/0004-Disable-eager-localhost-model-provider-probes.patch`
- **Base tag:** `v1.33.0` (`3b41dc26161f439597e42a189131869c46775d8c`)

## Purpose & Security Rationale
Phase 4 `strace` auditing inside `bwrap --unshare-net` revealed that Zed `v1.33.0` eagerly probes three local LLM endpoints at startup (`http://localhost:11434`, `http://localhost:1234/api/v0`, and `http://localhost:8080`), which also triggers `localhost` DNS resolution attempts on `127.0.0.1:53`. This patch disables those eager startup/settings-load probes so a clean launch generates zero `AF_INET`/`AF_INET6` connect/send or DNS traffic.

## Exact Files & Symbols Modified
- `crates/language_models/src/provider/ollama.rs`: Removed `this.authenticate(cx).detach()` inside `OllamaLanguageModelProvider::new`'s `observe_global::<SettingsStore>` callback (triggered when `default.json` loads).
- `crates/language_models/src/provider/lmstudio.rs`:
  - Removed `this.restart_fetch_models_task(cx)` inside `observe_global::<SettingsStore>` on initial settings load.
  - Removed eager `this.state.update(cx, |state, cx| state.restart_fetch_models_task(cx))` in `LmStudioLanguageModelProvider::new`.
- `crates/language_models/src/provider/llama_cpp.rs`:
  - Removed `this.authenticate(cx).detach()` inside `observe_global::<SettingsStore>` on URL change during initial settings load.
  - Removed eager `this.state.update(cx, |state, cx| state.restart_fetch_models_task(cx))` in `LlamaCppLanguageModelProvider::new`.
- `crates/agent/src/agent.rs`:
  - Removed the eager startup `LanguageModelRegistry::global(cx).update(cx, |registry, cx| registry.authenticate_providers(cx));` call inside `LanguageModels::new` (line 429–430), which otherwise iterated every registered provider (`ollama`, `lmstudio`, `llama_cpp`) and invoked `authenticate()` / `refresh_models()` at startup.

Struct/trait signatures, manual `authenticate()` / `refresh_models()` / `retry_authentication()` methods, Agent Panel, and external ACP (`agent_servers`) remain 100% intact.

## Rebase Risk & Conflict Resolution
- **Low risk.** Only 5 insertions / 8 deletions across 3 provider constructors.
- On future `vX.Y.Z` tags, ensure `new()` and its `observe_global::<SettingsStore>` closure do not invoke `authenticate(cx)` or `restart_fetch_models_task(cx)` automatically on startup.

## Verification
- `git am --3way` replays cleanly onto `0003`.
- Verified via `./_assistant_export/scripts/verify-zed.sh` Gate D1 (`strace -f -e trace=socket,connect,sendto,sendmsg` inside `bwrap --unshare-net` with `--unsetenv DISPLAY --unsetenv DBUS_SESSION_BUS_ADDRESS`).
