# assistant-agent

Self-contained, local-first AI agent daemon for **Fedora Linux 45** and **KDE Plasma 6 (Wayland)**, combining local `llama.cpp` / `llama-swap` inference, a deterministic policy gatekeeper with SQLite audit logging, a **Rust + Python hybrid coding engine** (`bubblewrap` sandbox + generic `SO_PEERCRED` IPC socket), isolated MCP tool servers, unified `agent-browser` + `@web_llm` automation, and a local React Web UI with native KDE desktop clients.

## Core Highlights

- **Local-First Inference (`127.0.0.1:8080`):** Runs `llama-server` (source-built Vulkan `RADV` + Zen 4 LTO) via `llama-swap` with on-demand loading and idle unloading (`primary` GPT-OSS 20B, `fast` Qwen 3.5 4B, `vision` Qwen 3.5 9B, `embed` nomic-embed-text-v1.5), and zero silent cloud fallbacks.
- **Deterministic Policy Gatekeeper (Tiers 0–4):** Evaluates every tool call before execution (`Tier 0` auto-run, `Tier 1` dry-run/action confirmation, `Tier 2` `pkexec` KDE Polkit escalation, `Tier 3` `scrypt` Send PIN + SHA-256 payload binding, `Tier 4` fail-closed deny) and logs all actions to SQLite WAL (`runtime/assistant_agent.db`).
- **Rust + Python Hybrid Coding Engine (`crates/`, `./bin/assistant-code`):** Combines `crates/assistant-policy` (symlink-resolved path policy + shell AST command validator) and `crates/assistant-code` (rootless `bubblewrap 0.13.1` sandbox with 10 stdio MCP tools: `code_mkdir`, `code_read`, `code_edit`, `code_write`, `code_glob`, `code_grep`, `code_run`, `code_bg_start`, `code_bg_logs`, `code_bg_stop`), unified **Plan / Ask / Code** modes, 4-choice approvals (`allow_once`, `always_allow`, `deny_once`, `block`), conflict-safe ephemeral diffs (`runtime/staging/`), SQLite `coding_command_history`, and `CodingPolicyStore` (`runtime/coding_policy.json`).
- **Orchestrator Modes & Custom Sub-Agent Pool:** Supports **Individual** and **Orchestrator** execution modes with Main Model selection in both modes (local `llama-swap`, configured Cloud API models, and `@web_llm`) plus `OrchestratorPolicyStore` (`runtime/orchestrator_policy.json`: Smart Auto when OFF vs. dynamic selection strictly inside `subagent_model_pool` when ON).
- **Generic `SO_PEERCRED` Local IPC Socket (`runtime/ipc/assistant-agent.sock`):** Serves the same FastAPI app over a dual-listener Unix domain socket (`runtime/ipc/` `0700`, socket `0600`, `lifespan="off"`, kernel `SO_PEERCRED` same-UID verification) for upcoming local IDE/client integrations, with generic `client_source` (`"web" | "ide" | "telegram"`) sidebar badges and live `session_created` / `session_updated` WebSocket sync. *(The earlier isolated Zed IDE & `crates/assistant-acp` bridge were retired in Task 15A.1.)*
- **Isolated MCP Servers & Connectors:** Runs local stdio MCP servers (`fedora_sys`, `dev_ops`, `web_search` via Podman SearXNG on `127.0.0.1:8888`, `files_rag`, `coding`, `kde_wayland`, opt-in multi-account `google` & `github`, plus custom MCPs) alongside explicit user-configured cloud API providers (`runtime/credentials/cloud_providers.json`).
- **Unified Browser & `@web_llm` Stack:** Uses the local `agent-browser` CLI (`runtime/tools/agent-browser`) driving system Google Chrome and an isolated `BrowserSubagent` with domain Allowlist/Blocklist/History (`runtime/browser_policy.json`), 3-choice unknown-domain approvals (`allow_once` / `always_allow` / `block`), action guardrails, and unified `@web_llm` (`gemini` / `chatgpt`) fallback.
- **Local Web UI & KDE Plasma Clients:** Serves a React/TypeScript operator console at `http://127.0.0.1:8787/` with **Console**, **Profile**, **Skills**, **MCPs**, **APIs**, **Browser**, **Workspace**, **Activity**, **System**, **Operations**, and **Settings** views, paired with KRunner (`Alt+Space` → `ai <prompt>`) and StatusNotifier tray clients.

## Quick Start

Open the Web UI at `http://127.0.0.1:8787/` or invoke KRunner with `Alt+Space` → `ai <prompt>`.

```bash
# Check stack health, services, loopback sockets, auth, and backups
python3 scripts/doctor.py

# Check systemd --user service status
systemctl --user status assistant-agent-llm.service assistant-agent-searxng.service \
  assistant-agent-daemon.service assistant-agent-krunner.service assistant-agent-tray.service --no-pager

# Create and verify an online SQLite backup
python3 scripts/maintain_runtime.py backup && python3 scripts/maintain_runtime.py verify
```

See [docs/runbook.md](docs/runbook.md) for service operations, troubleshooting, and test commands, and [docs/architecture.md](docs/architecture.md) for full system design.

## Documentation Index

| Document | Description |
| --- | --- |
| [docs/architecture.md](docs/architecture.md) | System architecture, Rust + Python coding engine, `SO_PEERCRED` IPC socket, orchestrator modes, REST/WS APIs, MCP servers, browser stack, and security invariants. |
| [docs/runbook.md](docs/runbook.md) | `systemd --user` management, health diagnostics, SQLite backup/restore, token rotation, troubleshooting, and Python/Rust/Web test suites. |
| [docs/phases.md](docs/phases.md) | Chronological build, benchmark, verification, and phase milestone log (Phases 0–15A.1). |
