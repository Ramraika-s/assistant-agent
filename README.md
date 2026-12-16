# assistant-agent

Self-contained, local-first AI assistant daemon for **Fedora Linux 45** and **KDE Plasma 6 (Wayland)** with a deterministic tiered policy gatekeeper, SQLite WAL audit logging, 6 isolated MCP tool servers, local multimodal vision, and native KDE integration.

## Architecture

```text
+------------------------------------------------------------------------+
| Thin Clients (Loopback & D-Bus)                                        |
|   - Local Web UI (http://127.0.0.1:8787/)                              |
|   - KRunner D-Bus Runner (org.assistantagent.KRunner, "ai <prompt>")   |
|   - KDE StatusNotifier Tray & Notifications (org.assistantagent.Tray)  |
+-----------------------------------+------------------------------------+
                                    | 127.0.0.1:8787 (Bearer Token + Host/Origin Guard)
                                    v
+------------------------------------------------------------------------+
| Core Daemon & Policy Gatekeeper (daemon/, FastAPI + WebSockets)        |
|   - Bounded ReAct Orchestrator + Modular Static System Prompt          |
|   - Deterministic PolicyEngine (Tier 0 / Tier 1 / Tier 2 / Hard-Deny)  |
|   - Local VisionInspector (vision.inspect_image)                       |
|   - SQLite WAL Storage (runtime/assistant_agent.db)                    |
+-------------------+-----------------------------------+----------------+
                    | 127.0.0.1:8080                    | MCP over stdio
                    v                                   v
+-----------------------------------+   +--------------------------------+
| Local Inference Router            |   | 6 Isolated MCP Tool Servers    |
|   - llama-swap (on-demand load &  |   |   - fedora_sys   (9 tools)     |
|     idle unload)                  |   |   - dev_ops      (8 tools)     |
|   - llama-server (Vulkan RADV +   |   |   - web_search   (2 tools) --> | SearXNG (127.0.0.1:8888)
|     Zen 4 LTO, ./bin/)            |   |   - files_rag    (8 tools)     |
+-----------------------------------+   |   - browser      (25 tools)    | Playwright (runtime/browser-profile/)
                                        |   - kde_wayland  (8 tools)     |
                                        +--------------------------------+
```

## Policy & Security Model

Every tool call passes through deterministic rules in `daemon/src/assistant_agent/policy/engine.py` before execution. The LLM never self-polices.

| Tier / Control | Mechanism | Behavior |
| --- | --- | --- |
| **Tier 0 (`tier_0_read_only`)** | `AUTO_ALLOW` | Executes read-only checks automatically (`get_current_time`, `systemd_status`, `disk_usage`, `git_status`, `web_search`, common-folder reads, `browser_snapshot`, `audio_status`). |
| **Tier 1 (`tier_1_local_write`)** | `REQUIRE_APPROVAL` | Forces `dry_run=True` preview (or external argument preview) and pauses for explicit user approval (`git_commit`, `systemd_user_action`, `files_rag` CoW writes & elevated reads, `clipboard_*`, `screenshot_capture`, `browser_click`/`type`). |
| **Tier 2 (`tier_2_privileged`)** | `REQUIRE_APPROVAL_AND_PKEXEC` | Requires explicit user approval AND executes via `pkexec` (native KDE Polkit prompt) for `systemd_system_action` and `dnf_install_upgrade`. Never uses `sudo`. |
| **Hard-Deny & DLP/SSRF** | Fail-closed `DENY` | Blocks unregistered tools, `sudo`, `setenforce`, `rm -rf /`, `mkfs`, `dd of=/dev/`, X11 tools (`xdotool`/`xclip`/`xsel`), `0.0.0.0`, null bytes, `/etc/shadow`, browser credential DBs, private-IP SSRF, and outbound secrets/local paths. |
| **Transport & Auth** | Loopback + Bearer Token | Services bind strictly to `127.0.0.1`. Protected HTTP/WS endpoints require `Authorization: Bearer <token>` from `0600` `runtime/daemon.token`, enforced with `Host`/`Origin` DNS-rebinding guards and `nosniff`/`DENY`/`no-referrer` headers. |

## `systemd --user` Services

| Unit | Role | Binding / Resources |
| --- | --- | --- |
| `assistant-agent-llm.service` | `llama-swap` inference router (`GGML_VK_VISIBLE_DEVICES=0`) | `127.0.0.1:8080`, `MemoryHigh=16G`, `MemoryMax=18G`, `NoNewPrivileges=yes` |
| `assistant-agent-searxng.service` | Rootless Podman SearXNG metasearch quadlet (`:Z` SELinux volume) | `127.0.0.1:8888`, `Memory=512m`, `DropCapability=ALL` |
| `assistant-agent-daemon.service` | FastAPI + WebSocket daemon, Web UI, 6 MCP servers, SQLite WAL | `127.0.0.1:8787`, `MemoryHigh=3G`, `MemoryMax=5G`, `NoNewPrivileges=no` (for `pkexec`) |
| `assistant-agent-krunner.service` | KDE Plasma 6 `org.kde.krunner1` D-Bus runner | `org.assistantagent.KRunner`, `MemoryHigh=256M`, `MemoryMax=512M` |
| `assistant-agent-tray.service` | KDE Plasma 6 StatusNotifierItem + interactive notifications | `org.assistantagent.Tray`, `MemoryHigh=256M`, `MemoryMax=512M` |

## MCP Tool Servers & Local Vision

- **`fedora_sys` (9 tools):** `get_current_time`, `systemd_status`, `journalctl_query`, `dnf_check_update`, `disk_usage`, `system_health` (Tier 0); `systemd_user_action` (Tier 1); `systemd_system_action`, `dnf_install_upgrade` (Tier 2 `pkexec`).
- **`dev_ops` (8 tools):** `git_status`, `git_diff`, `git_log`, `podman_ps`, `podman_logs` (Tier 0); `git_commit`, `podman_container_action`, `podman_sandbox_run` (Tier 1).
- **`web_search` (2 tools):** `web_search`, `fetch_page` (Tier 0 with outbound DLP & SSRF guards).
- **`files_rag` (8 tools):** `list_directory`, `read_file`, `search_files` (Tier 0 on `~/Documents`, `~/Downloads`, `~/Desktop`; Tier 1 elsewhere), `rag_index_directory`, `rag_query` (Tier 0), `write_or_edit_file`, `organize_directory`, `workspace_discard_or_restore` (Tier 1 CoW workspace).
- **`browser` (25 tools):** `@playwright/mcp` using isolated `runtime/browser-profile/` (Tier 0 navigation/snapshot/observation; Tier 1 interactive clicks/typing/forms; `browser_evaluate` / `browser_run_code_unsafe` / `browser_file_upload` / `browser_network_request` fail-closed `DENY`).
- **`kde_wayland` (8 tools):** `audio_status`, `display_and_session_info`, `desktop_notify` (Tier 0); `clipboard_read`, `clipboard_write`, `screenshot_capture`, `audio_set_control`, `power_profile_set` (Tier 1).
- **Built-in Vision (`vision.inspect_image`):** Local multimodal analysis via `Qwen 3.5 (9B) + mmproj` (Tier 0 for `runtime/screenshots/` and common folders; Tier 1 elsewhere), plus direct multimodal + tool-calling chat on both `Qwen 3.5 (4B)` and `Qwen 3.5 (9B)`.

## Local Model Profiles (`infra/llama-swap/config.yaml`)

| Profile | Model (`models/*.gguf`) | Params / Context | TTL | Notes |
| --- | --- | --- | --- | --- |
| `primary` | `gpt-oss-20b-Derestricted-MXFP4_MOE.gguf` | `20B` (`20.91B`) / `32768` | `300s` | Tools + `reasoning_effort` (`low` \| `medium` \| `high`); legacy `primary_deep` maps here with `high`. |
| `fast` | `Qwen3.5-4B-Uncensored-HauhauCS-Aggressive-Q8_0.gguf` + `mmproj` | `4B` / `32768` | `600s` | Fast multimodal + tools profile with per-request thinking toggle (`off` \| `on`, default `off`). |
| `vision` | `Qwen3.5-9B-Uncensored-HauhauCS-Aggressive-Q6_K.gguf` + `mmproj` | `9B` (`8.95B`) / `65536` | `300s` | Full multimodal + tools profile with per-request thinking toggle (`off` \| `on`, default `off`); also powers `vision.inspect_image`. |
| `embed` | `nomic-embed-text-v1.5.Q8_0.gguf` | `768`-dim / `8192` | `300s` | Non-exclusive embeddings server for `files_rag` and memory. |

## Daily Operator Commands

- **Web UI:** Open `http://127.0.0.1:8787/` in your browser.
- **KRunner:** Press `Alt+Space` and type `ai <prompt>` (or `ai` to open the Web UI).
- **Stack Health Diagnostic:**
  ```bash
  python3 scripts/doctor.py
  ```
- **SQLite Backup & Integrity Check:**
  ```bash
  python3 scripts/maintain_runtime.py backup
  python3 scripts/maintain_runtime.py verify
  ```
- **Full-Stack Live Audit:**
  ```bash
  python3 scripts/verify_full_stack_audit.py
  ```

See [docs/runbook.md](docs/runbook.md) for service management, backup/restore procedures, token rotation, troubleshooting, and test commands, and [docs/architecture.md](docs/architecture.md) for system architecture details.
