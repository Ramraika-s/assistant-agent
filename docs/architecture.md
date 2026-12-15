# Architecture — `assistant-agent`

## 1. Mission & Target Host

`assistant-agent` is a self-contained, local-first AI agent daemon for Fedora Linux and KDE Plasma (Wayland) built on a 4-layer Hub-and-Spoke architecture.

- **Hardware:** HP EliteBook 845 14-inch G11 — AMD Ryzen 7 8840HS (Zen 4, 8C/16T, AVX-512) + Radeon 780M (`gfx1103`, RDNA3), 32 GiB RAM (30.6 GiB usable unified memory).
- **OS & Desktop:** Fedora Linux 45 (`fc45.x86_64`), SELinux enforcing, `dnf5`, `systemd --user`, rootless Podman, KDE Plasma 6.8+ on Wayland (Qt 6, Frameworks 6, PipeWire, D-Bus, Polkit).

---

## 2. 4-Layer Hub-and-Spoke Architecture

```text
+-------------------------------------------------------------------+
| Layer 4: Thin Clients                                             |
|   - Local Web UI (web/)                                           |
|   - KRunner D-Bus + StatusNotifier Tray + Notifications (clients/) |
|   - Push-to-Talk Voice: PipeWire + whisper.cpp + Kokoro/Piper     |
+---------------------------------+---------------------------------+
                                  | 127.0.0.1 / runtime/*.sock
                                  v
+-------------------------------------------------------------------+
| Layer 2: Core Daemon & Policy Gatekeeper (daemon/)                |
|   - Python 3.13+ (uv), FastAPI                                    |
|   - Deterministic Policy Engine (assistant_agent/policy/)         |
|   - SQLite Audit Log (runtime/*.db)                               |
+----------------+---------------------------------+----------------+
                 | 127.0.0.1                       | MCP (stdio / local)
                 v                                 v
+---------------------------------+ +-------------------------------+
| Layer 1: Local Inference Engine | | Layer 3: Isolated MCP Servers |
|   - llama-swap (on-demand load  | |   - fedora_sys                |
|     & idle unload)              | |   - dev_ops                   |
|   - llama-server (source-built  | |   - files_rag                 |
|     Vulkan RADV + Zen 4 LTO)    | |   - kde_wayland               |
+---------------------------------+ |   - mcp-web-search (SearXNG)  |
                                    |   - mcp-browser (Playwright)  |
                                    +-------------------------------+
```

1. **Layer 1 — Local Inference Engine:** `llama-server` (built from source in `./llama.cpp` with Vulkan `RADV`, `-DGGML_NATIVE=ON`, `-DGGML_LTO=ON`, exposed via `./bin/`) managed on demand by `llama-swap` bound to `127.0.0.1` with automatic idle unloading.
2. **Layer 2 — Core Daemon & Policy Gatekeeper:** Python 3.13+ (`uv`) FastAPI daemon in `daemon/src/assistant_agent/` bound strictly to `127.0.0.1` or `runtime/*.sock`. Evaluates every tool call through deterministic policy logic in `daemon/src/assistant_agent/policy/` and records all requests, tiers, approvals, and outcomes in a SQLite audit log under `runtime/`.
3. **Layer 3 — Isolated MCP Tool Servers:** Scoped tool servers (`fedora_sys`, `dev_ops`, `files_rag`, `kde_wayland`), plus explicit outbound-network tools (`mcp-web-search` backed by rootless Podman SearXNG on `127.0.0.1`, and `mcp-browser` backed by Playwright MCP using `runtime/browser-profile/`).
4. **Layer 4 — Thin Clients:** Local Web UI (`web/`), KDE KRunner D-Bus runner + StatusNotifier tray + Approve/Deny notifications (`clients/krunner/`), and Push-to-Talk Voice (`clients/voice/` via PipeWire + `whisper.cpp` + Kokoro/Piper).

---

## 3. Deterministic Tiered Policy Table

Every tool call MUST pass through deterministic policy logic in `daemon/src/assistant_agent/policy/` before execution; the LLM never self-polices. Every tool request, policy tier, approval outcome, and execution result is persisted to the SQLite audit log.

| Tier | Risk Class | Gate / Approval Mechanism | Example Operations | Audit Requirement |
| --- | --- | --- | --- | --- |
| **Tier 0** | Read-Only | Auto-runs without user prompt | `systemctl status`, `journalctl`, `dnf5 check-update`, `git status`, file search/read, `browser_snapshot`, explicit web search | Logged to SQLite |
| **Tier 1** | Local Write / State Change | Generates dry-run preview/diff; requires explicit user approval | File edits/writes in allowlisted paths, local git operations, non-privileged service/container state changes | Logged to SQLite (with outcome) |
| **Tier 2** | Privileged / Destructive | Requires explicit user approval AND invokes `pkexec` (native KDE Polkit prompt) | System package installs (`dnf5`), privileged system configuration or destructive actions | Logged to SQLite (with outcome) |

- **No `sudo` workarounds:** NEVER configure passwordless `sudo`, cache passwords, or use `sudo -S`.

---

## 4. Hard Invariants

- **Local-First, Zero Silent Cloud Fallbacks:** All LLM inference runs locally via `llama-server` / `llama-swap` on `127.0.0.1`. If local inference is down or unreachable, fail loudly with an explicit error. Outbound network requests are permitted ONLY inside explicit, user-visible tools (`mcp-web-search`, `mcp-browser`).
- **Strict Localhost / Socket Binding:** Bind inference, daemon HTTP/WebSocket, and SearXNG strictly to `127.0.0.1` or `runtime/*.sock`. Never bind to `0.0.0.0`.
- **Wayland & PipeWire Native Only:** Never introduce X11-only tools or assumptions (`xdotool`, `xclip`, `xsel`, `DISPLAY`, `xrandr`, X11 keygrabs). Use KDE D-Bus (`org.kde.*`, `org.freedesktop.*`), KRunner D-Bus, `wl-clipboard`, XDG Desktop Portals, and PipeWire (`pw-record`, `pw-play`).
- **SELinux Enforcing:** Respect SELinux enforcing mode (`:Z` / `:z` bind-mount labels on rootless Podman volumes; never disable SELinux).
- **Sandboxing & Repo Hygiene:** Playwright MCP runs against an isolated profile under `runtime/browser-profile/`. File tools enforce an explicit directory allowlist and resolve symlinks (`Path.resolve()`) before access. `llama.cpp/`, `models/`, `bin/`, and `runtime/` remain strictly gitignored.
- **Memory & Battery Discipline:** Keep active AI memory under ~10–12 GiB via on-demand model loading and idle unloading in `llama-swap`.
