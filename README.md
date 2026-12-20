# assistant-agent

Self-contained, local-first AI agent daemon for **Fedora Linux 45** and **KDE Plasma 6 (Wayland)**, combining local `llama.cpp` / `llama-swap` inference, a deterministic policy gatekeeper with SQLite audit logging, a **Rust + Python hybrid coding engine** (`bubblewrap` sandbox + isolated local Zed IDE), isolated MCP tool servers, unified `agent-browser` + `@web_llm` automation, and a local React Web UI with native KDE desktop clients.

## Core Highlights

- **Local-First Inference (`127.0.0.1:8080`):** Runs `llama-server` (source-built Vulkan `RADV` + Zen 4 LTO) via `llama-swap` with on-demand loading and idle unloading (`primary` GPT-OSS 20B, `fast` Qwen 3.5 4B, `vision` Qwen 3.5 9B, `embed` nomic-embed-text-v1.5), and zero silent cloud fallbacks.
- **Deterministic Policy Gatekeeper (Tiers 0–4):** Evaluates every tool call before execution (`Tier 0` auto-run, `Tier 1` dry-run/action confirmation, `Tier 2` `pkexec` KDE Polkit escalation, `Tier 3` `scrypt` Send PIN + SHA-256 payload binding, `Tier 4` fail-closed deny) and logs all actions to SQLite WAL (`runtime/assistant_agent.db`).
- **Rust + Python Hybrid Coding Engine (`crates/`, `./bin/assistant-code`):** Combines `crates/assistant-policy` (symlink-resolved path policy + shell AST command validator) and `crates/assistant-code` (rootless `bubblewrap 0.13.1` sandbox with 10 stdio MCP tools: `code_mkdir`, `code_read`, `code_edit`, `code_write`, `code_glob`, `code_grep`, `code_run`, `code_bg_start`, `code_bg_logs`, `code_bg_stop`), unified **Plan / Ask / Code** modes, 4-choice approvals (`allow_once`, `always_allow`, `deny_once`, `block`), conflict-safe ephemeral diffs (`runtime/staging/`), SQLite `coding_command_history`, and `CodingPolicyStore` (`runtime/coding_policy.json`).
- **Orchestrator Modes & Custom Sub-Agent Pool:** Supports **Individual** and **Orchestrator** execution modes with Main Model selection in both modes (local `llama-swap`, configured Cloud API models, and `@web_llm`) plus `OrchestratorPolicyStore` (`runtime/orchestrator_policy.json`: Smart Auto when OFF vs. dynamic selection strictly inside `subagent_model_pool` when ON).
- **Hardened Isolated Zed IDE & ACP Bridge (`./bin/zed`, `./bin/assistant-acp`, `crates/assistant-acp`, `infra/zed/zed-launcher.sh`):** Two-folder workflow builds Zed in `/home/shivam/Desktop/zed` and stages compiled binaries into gitignored `./zed/bin/zed` and `./zed/libexec/zed-editor`. Launches inside rootless `bwrap --unshare-net` (pure Wayland + Radeon 780M Vulkan, zero X11/session D-Bus leakage, full XDG isolation over `--tmpfs "$HOME"`, `runtime/acp/` directory mount, `--tmpfs`/`--ro-bind /dev/null` secret masking) with Enforced-Key Merge syncing `config/zed/settings.json` into `runtime/zed-data/config/settings.json`. The native Rust ACP v1 bridge connects solely over `runtime/acp/assistant-acp.sock` (`0600`, kernel `SO_PEERCRED` same-UID auth, `lifespan="off"` dual listener) for full two-way Zed ↔ Web UI sync (`model` picker with Local + Cloud + `@web_llm`, `mode`, `execution_mode`, streaming chunks/tools/`locations`/`diff`/`plan`, 4-choice synchronized approvals, and live `Zed` sidebar badge).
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

# Inspect isolated Zed launcher bwrap flags & verify version (no GUI launched)
./bin/zed --print-bwrap-cmd
./bin/zed --version

# Create and verify an online SQLite backup
python3 scripts/maintain_runtime.py backup && python3 scripts/maintain_runtime.py verify
```

See [docs/runbook.md](docs/runbook.md) for service operations, isolated Zed workflow, troubleshooting, and test commands, and [docs/architecture.md](docs/architecture.md) for full system design.

## Documentation Index

| Document | Description |
| --- | --- |
| [docs/architecture.md](docs/architecture.md) | System architecture, Rust + Python coding engine, isolated Zed launcher, orchestrator modes, REST/WS APIs, MCP servers, browser stack, and security invariants. |
| [docs/runbook.md](docs/runbook.md) | `systemd --user` management, health diagnostics, isolated Zed workflow, SQLite backup/restore, token rotation, troubleshooting, and Python/Rust/Web test suites. |
| [docs/phases.md](docs/phases.md) | Chronological build, benchmark, verification, and phase milestone log (Phases 0–14D; upcoming Phase 15). |
| [docs/zed/README.md](docs/zed/README.md) | Imported Zed offline / local-ACP fork workspace notes and promotion checklist. |
| [docs/zed/fork-ledger.md](docs/zed/fork-ledger.md) | Imported Zed fork audit ledger, patch checksums, and verification gates. |
