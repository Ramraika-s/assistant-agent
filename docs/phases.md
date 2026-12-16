# Phases & Benchmark Log

## Phase Status

| Phase | Scope | Status | Notes |
| --- | --- | --- | --- |
| Phase 0 | Repo bootstrap (`AGENTS.md`, `.gitignore`, `docs/`) | In Progress | Task 0.1 (Repository Bootstrap) |
| Phase 1 | Source-built Vulkan + Zen 4 LTO `llama.cpp` + `llama-swap` + `systemd --user` + 780M benchmark | Complete | Tasks 1.1–1.4 verified; `assistant-agent-llm.service` enabled on `127.0.0.1:8080` |
| Phase 2 | Core Daemon + Policy Gatekeeper + SQLite Audit + `mcp-fedora-sys` + `mcp-dev` + Local Web UI | Complete | Tasks 2.1–2.6 verified; `assistant-agent-daemon.service` active on `127.0.0.1:8787` |
| Phase 3 | Playwright MCP (isolated profile) + SearXNG (rootless Podman) + `mcp-files-rag` | Complete | Tasks 3.1–3.4 verified; 5 MCP servers active inside `assistant-agent-daemon.service` on `127.0.0.1:8787` |
| Phase 4 | `mcp-kde-wayland` + KRunner D-Bus + Approve/Deny notifications + Tray + `systemd --user` timers | Complete | Tasks 4.1–4.4 verified; 5 `systemd --user` services active (`llm`, `searxng`, `daemon`, `krunner`, `tray`) |
| Phase 5 | Security Hardening, Push-to-talk Voice (`PipeWire` + `whisper.cpp` + `Kokoro`/`Piper`) + optional ROCm benchmark | Complete | Tasks 5.1–5.4 verified; bearer auth, DNS-rebinding guard, online SQLite backups, Web UI polish & `scripts/doctor.py` live |
| Phase 6 | Repo Docs, Modular Prompts, Model Reasoning/Traces & Operator Console Overhaul | Complete | Tasks 6.1–6.4 verified (`README.md`/`docs/runbook.md`, modular prompts, `reasoning_content`/tool traces, hybrid memory, Chat UX overhaul, `Profile`/`System`/`Settings` pages, combined Chrome DevTools audit) |
| Phase 7 | Operator Maintenance, Prompt Hygiene & Ops Control Plane | Complete | Tasks 7.1–7.2 verified: greeting zero-tool-call prompt fix, uploads-safe runtime maintenance, bearer-protected `/ops/*` backend, and dedicated `Operations` Web UI page |
| Phase 8 | Qwen 3.5 Multimodal+Tools Upgrade, Unified Thinking Controls & Agent Ergonomics | In Progress | Tasks 8.1–8.3 verified: Qwen 3.5 (4B/9B) multimodal+tools + unified thinking; hot-reloadable `skills/` engine & page; lossless 2-stage `/compact`, auto-compaction & live Context Meter |

---

## Phase 1 — Build & Benchmark Records

### Host Vulkan / Fedora Preflight Output

- **OS / Kernel:** Fedora Linux 45 (KDE Plasma Desktop Edition), `7.3.8-300.fc45.x86_64`
- **CPU:** AMD Ryzen 7 8840HS w/ Radeon 780M Graphics (8 physical cores / 16 threads; `avx512f`, `avx512_vnni`, `avx512_bf16`)
- **Memory & iGPU GTT:** 30 GiB system RAM (`card1`: 0.50 GiB VRAM, 24.00 GiB GTT)
- **GPU & Mesa/RADV Driver (`vulkaninfo --summary`):** `AMD Radeon 780M Graphics (RADV PHOENIX)`, `radv`, `Mesa 26.2.8`, Vulkan `1.4.354`
- **Build Toolchain:** `git 2.56.1`, `cmake 4.3.0`, `ninja 1.13.2`, `g++ (GCC) 16.2.1`, `glslc` (`shaderc v2026.4`), `pkg-config 2.5.1`, `ccache 4.13.6`, `vulkan 1.4.363`, `libcurl 8.21.0`

### `llama.cpp` Git Commit Hash & CMake Flags

- **Upstream Commit Hash:** `08c00f2becc85024ef5cb4d705e402bf9a65b0a0` (`08c00f2 mtmd : cast F32 K/V to F16 before attention permutation (#34737)`)
- **Build Date:** 2026-12-16
- **CMake Flags:** `-G Ninja -DCMAKE_BUILD_TYPE=Release -DGGML_VULKAN=ON -DGGML_NATIVE=ON -DGGML_LTO=ON -DGGML_CCACHE=ON -DLLAMA_BUILD_TESTS=OFF -DLLAMA_BUILD_EXAMPLES=OFF -DLLAMA_BUILD_SERVER=ON`
- **`./bin/llama-server --version`:** `version: 1.1.1-dev (build 1, commit 08c00f2)` (`built with GNU 16.2.1 for Linux x86_64`)
- **Symlinked `./bin/` Outputs:** `./bin/llama-server`, `./bin/llama-bench`, `./bin/llama-cli` -> `../llama.cpp/build/bin/*`

### `llama-bench` Metrics

Device selected: `Vulkan0: AMD Radeon 780M Graphics (RADV PHOENIX) (25088 MiB, 24183 MiB free)` (`GGML_VK_VISIBLE_DEVICES=0`, `llvmpipe` excluded).

| Date | Model / Quant | Context / Batch | Prefill (tok/s) | Decode (tok/s) | Peak RAM (GiB) | Notes |
| --- | --- | --- | --- | --- | --- | --- |
| 2026-12-16 | `Qwen3.5-9B-Uncensored-HauhauCS-Aggressive-Q6_K.gguf` (`6.84 GiB`, `8.95 B`) | `p=512, n=128, d=0, r=3` (`f16` KV, FA=1, `-ngl 99 -t 8`) | `245.25 ± 0.79` | `5.69 ± 0.00` | `~6.84 GiB` model (host `free -h`: `6.8Gi` -> `4.9Gi` used) | Test A (`f16` KV) |
| 2026-12-16 | `Qwen3.5-9B-Uncensored-HauhauCS-Aggressive-Q6_K.gguf` (`6.84 GiB`, `8.95 B`) | `p=512, n=128, d=0, r=3` (`bf16` KV, FA=1, `-ngl 99 -t 8`) | `227.19 ± 1.03` | `5.67 ± 0.01` | `~6.84 GiB` model | Test B (`bf16` KV) |
| 2026-12-16 | `Qwen3.5-9B-Uncensored-HauhauCS-Aggressive-Q6_K.gguf` (`6.84 GiB`, `8.95 B`) | `p=512, n=128, d=4096, r=2` (`f16` KV, FA=1, `-ngl 99 -t 8`) | `219.64 ± 3.18` | `5.56 ± 0.00` | `~6.84 GiB` model | Test C (`d=4096`, `f16` KV) |

```text
=== Test A: f16 KV Cache, Flash Attention ON (-ngl 99 -t 8 -fa 1 -ctk f16 -ctv f16 -p 512 -n 128 -r 3) ===
| model                          |       size |     params | backend    | ngl |  fa |            test |                  t/s |
| ------------------------------ | ---------: | ---------: | ---------- | --: | --: | --------------: | -------------------: |
| qwen35 9B Q6_K                 |   6.84 GiB |     8.95 B | Vulkan     |  99 |   1 |           pp512 |        245.25 ± 0.79 |
| qwen35 9B Q6_K                 |   6.84 GiB |     8.95 B | Vulkan     |  99 |   1 |           tg128 |          5.69 ± 0.00 |

=== Test B: bf16 KV Cache, Flash Attention ON (-ngl 99 -t 8 -fa 1 -ctk bf16 -ctv bf16 -p 512 -n 128 -r 3) ===
| model                          |       size |     params | backend    | ngl | type_k | type_v |  fa |            test |                  t/s |
| ------------------------------ | ---------: | ---------: | ---------- | --: | -----: | -----: | --: | --------------: | -------------------: |
| qwen35 9B Q6_K                 |   6.84 GiB |     8.95 B | Vulkan     |  99 |   bf16 |   bf16 |   1 |           pp512 |        227.19 ± 1.03 |
| qwen35 9B Q6_K                 |   6.84 GiB |     8.95 B | Vulkan     |  99 |   bf16 |   bf16 |   1 |           tg128 |          5.67 ± 0.01 |

=== Test C: Deeper Context Sanity Check (-d 4096, f16 KV, FA ON, -r 2) ===
| model                          |       size |     params | backend    | ngl |  fa |            test |                  t/s |
| ------------------------------ | ---------: | ---------: | ---------- | --: | --: | --------------: | -------------------: |
| qwen35 9B Q6_K                 |   6.84 GiB |     8.95 B | Vulkan     |  99 |   1 |   pp512 @ d4096 |        219.64 ± 3.18 |
| qwen35 9B Q6_K                 |   6.84 GiB |     8.95 B | Vulkan     |  99 |   1 |   tg128 @ d4096 |          5.56 ± 0.00 |
```

### MoE Benchmarks & `llama-swap` 4-Model Verification (Task 1.3)

#### MoE `llama-bench` Metrics (`Vulkan0`, `GGML_VK_VISIBLE_DEVICES=0`, `-ngl 99 -t 8 -fa 1 -p 512 -n 128 -r 3`)

| Date | Model | Size / Params | Prefill (`pp512` tok/s) | Decode (`tg128` tok/s) | Host `free -h` |
| --- | --- | --- | --- | --- | --- |
| 2026-12-16 | `gpt-oss-20b-Derestricted-MXFP4_MOE.gguf` | `11.27 GiB` / `20.91 B` (`MXFP4 MoE`) | `382.40 ± 74.74` | `12.24 ± 0.13` | `6.1Gi` -> `5.8Gi` used |
| 2026-12-16 | `Ling-3.0-tiny-abliterated-APEX-I-Quality.gguf` | `5.37 GiB` / `7.89 B` (`bailingmoe3 A1.3B Q6_K`) | `562.03 ± 177.78` | `25.98 ± 2.20` | `6.1Gi` -> `5.8Gi` used |

#### `llama-swap` 4-Model Profile & Tool-Calling Verification

- **`llama-swap` Version:** `version: v283 (e1bd8cb), built at 2026-12-15T05:34:18Z` (`./bin/llama-swap -version`)
- **Binding & Config Validation:** `config is valid: 4 model(s), 0 peer(s)`; relative paths from repo root (`WorkingDirectory`); verified listening strictly on `127.0.0.1:8080` (`ss -tlnp | grep 8080`).
- **Configured Profiles (`infra/llama-swap/config.yaml`):**
  - `primary`: `models/gpt-oss-20b-Derestricted-MXFP4_MOE.gguf` (`ttl: 300`, `-c 32768 -fa on --jinja`, exclusive group `llm`)
  - `fast`: `models/Ling-3.0-tiny-abliterated-APEX-I-Quality.gguf` (`ttl: 300`, `-c 32768 -fa on --jinja`, exclusive group `llm`)
  - `vision`: `models/Qwen3.5-9B-Uncensored-HauhauCS-Aggressive-Q6_K.gguf` + `--mmproj` (`ttl: 180`, `-c 16384 -fa on -ctk bf16 -ctv bf16 --jinja --presence-penalty 1.5`, exclusive group `llm`)
  - `embed`: `models/nomic-embed-text-v1.5.Q8_0.gguf` (`ttl: 300`, `--embeddings --pooling mean -c 8192`, non-exclusive group `embeddings`, `persistent: false`)

| Check | Model / Mode | Result | Latency | Tokens / Details |
| --- | --- | --- | --- | --- |
| Check 1 — `fast` | `Ling-3.0-tiny` (`enable_thinking: false`) | PASS | `7.26s` | `prompt=259`, `completion=19`, called `check_systemd_unit({"unit":"firewalld.service"})` |
| Check 2 — `primary` | `gpt-oss-20b` (`reasoning_effort: "low"`) | PASS | `15.97s` | `prompt=173`, `completion=37`, `reasoning_content chars=55`, called `check_disk_usage({"path":"/"})`, `delete_path` not called |
| Check 3 — `vision` | `Qwen3.5-9B + mmproj` (`enable_thinking: false`) | PASS | `21.14s` | `prompt=293`, `completion=28`, called `list_podman_containers({"all":false})` |
| Check 4 — `embed` | `nomic-embed-text-v1.5` (`/v1/embeddings`) | PASS | `1.29s` | `prompt=11`, `768`-dim float vector |

### `systemd --user` Service & Phase 1 Closure (Task 1.4)

- **Unit & Installer:** `infra/systemd/assistant-agent-llm.service` and `infra/systemd/install-llm-service.sh` (`systemd-analyze --user verify` exited 0; symlinked to `/home/shivam/.config/systemd/user/assistant-agent-llm.service`).
- **Service Isolation & Resource Limits:** `WorkingDirectory=/home/shivam/Desktop/assistant-agent`, `Environment=GGML_VK_VISIBLE_DEVICES=0`, `KillMode=control-group`, `TimeoutStopSec=15`, `MemoryAccounting=yes`, `MemoryHigh=16G`, `MemoryMax=18G`, `NoNewPrivileges=yes`, `PrivateTmp=yes`.
- **Listening Socket:** `127.0.0.1:8080` (`ss -tlnp | grep 8080` confirmed).
- **Tool-Calling Verification under `systemd --user` (`scripts/verify_tool_calling.py`):**
  - Check 1 (`fast` / `Ling-3.0-tiny`): PASS (`8.19s`)
  - Check 2 (`primary` / `gpt-oss-20b`): PASS (`17.63s`)
  - Check 3 (`vision` / `Qwen3.5-9B + mmproj`): PASS (`21.32s`)
  - Check 4 (`embed` / `nomic-embed-text-v1.5`): PASS (`1.29s`)
- **Lifecycle Verification:** `systemctl --user restart` -> `active`; `systemctl --user stop` -> `no llama-server running` (`pgrep -a llama-server` empty); `systemctl --user enable --now assistant-agent-llm.service` -> `enabled` and `active (running)`.

---

## Phase 2 — Core Daemon, Policy Engine & MCP Tooling

### Core Daemon Foundation (Task 2.1)

- **Package & Environment (`daemon/pyproject.toml`, `daemon/uv.lock`):** Python 3.13+ package (`assistant-agent`, `hatchling` build backend) with minimal Task 2.1 dependencies (`pydantic>=2.10` runtime; `pytest`, `ruff` dev).
- **Config (`daemon/src/assistant_agent/config.py`):** `ModelProfile` and `DaemonConfig` enforcing strict loopback-only `daemon_host` (`127.0.0.1` / `::1`) and `llm_base_url` (rejects `0.0.0.0`, external hosts, embedded credentials, and cloud endpoints), with Phase 1 sampling presets (`primary`, `primary_deep`, `fast`, `vision`).
- **SQLite WAL Storage (`daemon/src/assistant_agent/storage/db.py`):** Stdlib `sqlite3` with `PRAGMA journal_mode=WAL`, `PRAGMA foreign_keys=ON`, `PRAGMA busy_timeout=5000`, idempotent schema migrations (`sessions`, `messages`, `audit_log`, `approvals`), and typed CRUD/audit/approval helpers.
- **Deterministic Policy Gatekeeper (`daemon/src/assistant_agent/policy/engine.py`):** Fail-closed `PolicyEngine` with Tier 0 (`AUTO_ALLOW`), Tier 1 (`REQUIRE_APPROVAL` + dry-run), Tier 2 (`REQUIRE_APPROVAL_AND_PKEXEC`), hard-deny argument guards (`sudo`, `setenforce`, `rm -rf /`, `mkfs`, `dd of=/dev/`, X11 tools, `0.0.0.0`, null bytes), and `Path.resolve()` allowlist enforcement.
- **Verification:** `uv run ruff check . && uv run ruff format --check .` and `uv run pytest -v` passed on `daemon/`.

### MCP Server: `mcp_servers/fedora_sys` (Task 2.2)

- **Package & Transport (`mcp_servers/fedora_sys/`):** Standalone Python 3.13+ `uv` package (`mcp==1.30.0` / `FastMCP("fedora_sys")` over stdio, `pydantic>=2.10`, `hatchling` build backend).
- **Strict Input Validation & Safety (`validators.py`, `tools.py`):** Zero `shell=True`, zero `sudo` (Tier 2 uses `pkexec` as `argv[0]`), 8,000-char stdout/stderr truncation (`... [truncated]`), strict allowlist regexes for `systemd` units and `dnf5` packages, `journalctl` line/priority/since guards, and `dry_run=True` default previews for Tier 1/2 actions.
- **8 Registered Tools (`server.py`):** Tier 0 (`systemd_status`, `journalctl_query`, `dnf_check_update`, `disk_usage`, `system_health`), Tier 1 (`systemd_user_action`), Tier 2 (`systemd_system_action`, `dnf_install_upgrade`), aligned 1:1 with `fedora_sys.*` rules in `daemon/src/assistant_agent/policy/engine.py`.
- **Verification:** `ruff check`, `ruff format --check`, `pytest -v` (unit + mocked `pkexec`/`dnf5` + live Fedora 45 smoke tests + end-to-end MCP stdio JSON-RPC test), and `daemon` test suite passed.

### MCP Server: `mcp_servers/dev_ops` (Task 2.3)

- **Package & Transport (`mcp_servers/dev_ops/`):** Standalone Python 3.13+ `uv` package (`mcp==1.30.0` / `FastMCP("dev_ops")` over stdio, `pydantic>=2.10`, `hatchling` build backend).
- **Security & Validation (`validators.py`, `tools.py`):** Zero `shell=True`, zero `sudo`/`--privileged`/`--network=host`/`--pid=host`/`--ipc=host`/`0.0.0.0`, 8,000-char output truncation (`... [truncated]`), strict `Path.resolve()` + git worktree checks, relative-only git pathspecs (no `-f` or `-A`), strict container/image regexes, and hardened `podman_sandbox_run` (`--network=none`, `--read-only`, `--tmpfs`, `--cap-drop=ALL`, `--security-opt=no-new-privileges`, `:ro,Z` SELinux bind label).
- **8 Registered Tools (`server.py`):** Tier 0 (`git_status`, `git_diff`, `git_log`, `podman_ps`, `podman_logs`), Tier 1 (`git_commit`, `podman_container_action`, `podman_sandbox_run` with `dry_run=True` default), aligned 1:1 with `dev_ops.*` rules in `daemon/src/assistant_agent/policy/engine.py`.
- **Verification:** `ruff check`, `ruff format --check`, `pytest -v` (unit + mocked `subprocess.run` + isolated `tmp_path` git repo + live `podman_ps` smoke test + end-to-end MCP stdio JSON-RPC test), and `daemon` test suite passed.

### Core Agent Hub & FastAPI HTTP/WS API (Task 2.4)

- **Local LLM Client (`daemon/src/assistant_agent/llm/client.py`):** `LocalLLMClient` (`httpx.AsyncClient`) targeting strictly `config.llm_base_url` (`http://127.0.0.1:8080/v1`), mapping `ModelProfile` presets to Phase 1 verified payloads and raising `LocalLLMUnavailableError` with zero silent cloud fallbacks.
- **MCP Stdio Hub (`daemon/src/assistant_agent/mcp/hub.py`):** `AsyncExitStack`-managed stdio `ClientSession` hub for `fedora_sys` and `dev_ops` with `server__tool` <-> `server.tool` wire/canonical bijection.
- **Policy-Gated Orchestrator (`daemon/src/assistant_agent/agent/orchestrator.py`):** Bounded ReAct loop (`max_steps=8`) enforcing `PolicyEngine.evaluate`, forcing `dry_run=True` on Tier 1/2 to generate `pending` approvals, and executing `dry_run=False` only after explicit approval resolution.
- **FastAPI HTTP & WebSocket API (`daemon/src/assistant_agent/api/app.py`, `main.py`):** Bound strictly to `127.0.0.1:8787` with loopback-only CORS regex, exposing `/health`, `/models`, `/sessions`, `/sessions/{id}/messages`, `/sessions/{id}/chat`, `/approvals`, `/approvals/{id}/resolve`, `/audit`, and `WS /ws/sessions/{id}`.
- **Verification:** `ruff check`, `ruff format --check`, `pytest -v` (61 passed), `py_compile scripts/verify_daemon_e2e.py`, `ss -tlnp | grep 8787` (`127.0.0.1:8787`), live `scripts/verify_daemon_e2e.py` against `assistant-agent-llm.service` (executed `fedora_sys.disk_usage` via `fast` profile and audited in SQLite), and clean shutdown (`pgrep` empty).

### Local Web UI (`web/`, Task 2.5)

- **Package & Build (`web/package.json`, `web/vite.config.ts`, `web/pnpm-lock.yaml`):** TypeScript + React 19 + Vite 6 + Vitest 3 managed with `pnpm`, dev server bound strictly to `127.0.0.1:5173`.
- **Loopback API & WS Client (`web/src/lib/api.ts`, `web/src/types.ts`):** 1:1 typed wrappers for all daemon REST endpoints and `WS /ws/sessions/{id}`, validating loopback-only base URLs (`127.0.0.1` / `localhost` / `::1`) and surfacing HTTP 503 (`LocalLLMUnavailableError`) cleanly.
- **Operator Console UI (`web/src/App.tsx`, `components/*`, `styles.css`):** Warm paper/stone/charcoal-gold operator console with Status Bar (daemon, LLM router, MCP server counts, pending approvals), Session Sidebar, Console Timeline (reasoning trace, inline tool cards, Tier 1/2 interactive Approval Cards with `pkexec` callout and dry-run preview), and filterable Audit Log view.
- **Verification:** `pnpm typecheck`, `pnpm test --run` (7 passed across `api.test.ts` and `App.test.tsx`), and `pnpm build` passed.

### Static Web UI Serving, `systemd --user` Daemon & Phase 2 Closure (Task 2.6)

- **Static SPA Serving (`daemon/src/assistant_agent/api/app.py`):** Serves built `web/dist/` (`GET /` -> `index.html`, `/assets` static mount) after all API and WebSocket routes; skips cleanly when `dist/` is absent.
- **`systemd --user` Service (`infra/systemd/assistant-agent-daemon.service`, `install-daemon-service.sh`):** Symlinked to `~/.config/systemd/user/assistant-agent-daemon.service`, `KillMode=control-group`, `MemoryHigh=2G`, `MemoryMax=4G`, `PrivateTmp=yes`, `NoNewPrivileges=no` (required for Tier 2 `pkexec`), `After=network.target assistant-agent-llm.service`.
- **Verification:** `daemon` `ruff` + `pytest -v` (63 passed), `bash -n`, `systemd-analyze --user verify`, `systemctl --user enable --now`, `ss -tlnp | grep 8787` (`127.0.0.1:8787`), `GET /` HTTP 200 `text/html; charset=utf-8`, live `scripts/verify_daemon_e2e.py`, and `systemctl --user stop` -> `stopped cleanly` -> `systemctl --user start` -> `active`.

---

## Phase 3 — Web Search, Isolated Browser & Local RAG

### Rootless Podman SearXNG & `mcp_servers/web_search` (Task 3.1)

- **Rootless Podman Quadlet (`infra/podman/`):** `assistant-agent-searxng.container` (`docker.io/searxng/searxng:latest`, `PublishPort=127.0.0.1:8888:8080`, SELinux `:Z` bind mount `runtime/searxng:/etc/searxng:Z`, `DropCapability=ALL` + `AddCapability=CHOWN SETGID SETUID`, `Memory=512m`), `searxng/settings.yml.template` (`formats: [html, json]`, `limiter: false`), and `install-searxng-quadlet.sh` (generates 64-hex-char secret into gitignored `runtime/searxng/settings.yml` and symlinks into `~/.config/containers/systemd/`).
- **MCP Server (`mcp_servers/web_search/`):** Standalone Python 3.13+ `uv` package (`mcp==1.30.0` / `FastMCP("web_search")` over stdio, `httpx`, `beautifulsoup4`, `pydantic`).
  - `dlp.py`: `validate_outbound_text` (blocks >300 chars, local paths `/home/`, `/root/`, `/etc/`, `/var/`, `~/`, `file://`, current username in path/credential context, private keys, API keys/tokens, emails, credit-card-like sequences, and credential assignments before any network call), `validate_public_url` (blocks non-`http(s)`, embedded credentials, local hostnames, DNS resolving to loopback/private/link-local/reserved/multicast/unspecified IPs, and DLP payloads in URL path/query/fragment), and `validate_searxng_base_url` (strictly loopback).
  - `tools.py`: `web_search` (local SearXNG JSON query, fails loudly if unreachable) and `fetch_page` (SSRF-guarded with per-hop `httpx` request hook blocking redirect-to-loopback, BeautifulSoup `<script>`/`<style>`/`<noscript>` stripping, and clean truncation).
- **Policy Alignment (`daemon/src/assistant_agent/policy/engine.py`):** Registered `web_search.web_search` and `web_search.fetch_page` as `PolicyTier.TIER_0_READ_ONLY` (`AUTO_ALLOW`, `requires_dry_run=False`).
- **Verification:**
  - Stage 1: `bash -n infra/podman/install-searxng-quadlet.sh`, `mcp_servers/web_search` `ruff check` + `ruff format --check` + `pytest -v` (47 passed, including DLP, SSRF, redirect-to-loopback, mocked SearXNG/`fetch_page`, and real MCP stdio tests), and `daemon` `ruff check` + `ruff format --check` + `pytest -v` (65 passed).
  - Stage 2: `./infra/podman/install-searxng-quadlet.sh` + `podman pull docker.io/searxng/searxng:latest` + `systemctl --user start assistant-agent-searxng.service` -> `active (running)`; `ss -tlnp | grep 8888` confirmed `127.0.0.1:8888`; live `mcp_web_search.tools.web_search('Fedora Linux dnf5', max_results=3)` returned HTTP 200 (`ok: true`, `count: 3`).

### MCP Server: `mcp_servers/files_rag` (Task 3.2)

- **Package & Transport (`mcp_servers/files_rag/`):** Standalone Python 3.13+ `uv` package (`mcp==1.30.0` / `FastMCP("files_rag")` over stdio, `pydantic>=2.10`, `httpx>=0.28`, `pypdf>=5.0`, `sqlite-vec==0.1.9` native SQLite extension verified via `select vec_version() -> ('v0.1.9',)`).
- **Deterministic Sensitivity Classifier (`sensitivity.py`):** Resolves every path via `Path.resolve(strict=False)` before classification (`TIER_0_COMMON` for non-sensitive paths inside `~/Documents`, `~/Downloads`, `~/Desktop`; `TIER_1_ELEVATED` for paths outside common roots or matching sensitive dirs/patterns/dotfiles; `HARD_DENY` for `/etc/shadow`, `/etc/gshadow`, `/etc/sudoers*`, `/dev/*`, `/proc/*/mem`, browser credential/cookie DBs, and `runtime/searxng` / `runtime/assistant_agent.db*`).
- **Copy-on-Write Workspace Staging (`workspace.py`):** Stages edits and relative directory moves inside `runtime/workspace/<job_id>/` (`manifest.json`, `original/`, `staged/`) with unified diff previews, external drift detection on apply, and full `discard` / `restore` rollback.
- **Local Hybrid RAG (`rag_store.py`):** SQLite WAL + FTS5 BM25 + `sqlite-vec` (`vec0` `distance_metric=cosine`, 768-dim) combined via RRF, targeting strictly loopback `http://127.0.0.1:8080/v1/embeddings` (`model="embed"`, `nomic-embed-text-v1.5`), with incremental `(mtime_ns, size_bytes, sha256)` indexing and `pypdf` PDF extraction.
- **8 Registered Tools & Policy Alignment (`server.py`, `daemon/src/assistant_agent/policy/engine.py`):** `list_directory`, `read_file`, `search_files` (Tier 0 on common roots, dynamic Tier 1 escalation + `dry_run=True` metadata preview on elevated/sensitive paths, `DENY` on hard-denied paths), `rag_index_directory`, `rag_query`, `write_or_edit_file`, `organize_directory`, `workspace_discard_or_restore`.
- **Verification:** `mcp_servers/files_rag` `ruff check` + `ruff format --check` + `pytest -v` (17 passed, including live `nomic-embed-text-v1.5` smoke test against `127.0.0.1:8080` and real MCP stdio test) and `daemon` `ruff check` + `ruff format --check` + `pytest -v` (67 passed).

### Headed KDE Wayland Playwright MCP (`mcp_servers/browser/`, Task 3.3)

- **Package & Chromium (`mcp_servers/browser/package.json`, `pnpm-lock.yaml`):** Installed `@playwright/mcp 0.0.87` locally with `pnpm` and user-space Playwright Chromium (`chromium-1259`, Chrome for Testing `160.0.8195.19`) into gitignored `runtime/playwright-browsers/` (`ldd` confirmed all shared libraries resolved).
- **Headed Wayland Config & Wrapper (`playwright-mcp.config.json`, `run_browser_mcp.sh`):** Headed mode (`headless: false`), `--ozone-platform-hint=auto` (`WAYLAND_DISPLAY=wayland-1`), isolated profile at `runtime/browser-profile/`, zero stdout logging in wrapper.
- **25 Exposed `@playwright/mcp` Tools (`scripts/verify_browser_mcp.py`):** `browser_click`, `browser_close`, `browser_console_messages`, `browser_drag`, `browser_drop`, `browser_emulate_media`, `browser_evaluate`, `browser_file_upload`, `browser_fill_form`, `browser_find`, `browser_handle_dialog`, `browser_hover`, `browser_navigate`, `browser_navigate_back`, `browser_network_request`, `browser_network_requests`, `browser_press_key`, `browser_resize`, `browser_run_code_unsafe`, `browser_select_option`, `browser_snapshot`, `browser_tabs`, `browser_take_screenshot`, `browser_type`, `browser_wait_for`.
- **Policy Alignment (`daemon/src/assistant_agent/policy/engine.py`):** Added `tool_supports_dry_run` flag, registered Tier 0 observation/navigation tools (`browser_navigate`, `browser_snapshot`, `browser_tabs` `action="list"`, etc.) and Tier 1 interactive tools (`browser_click`, `browser_type`, `browser_fill_form`, `browser_press_key`, `browser_select_option`, `browser_hover`, `browser_drag`, `browser_drop`, `browser_handle_dialog`, mutating `browser_tabs`) with `tool_supports_dry_run=False`, kept `browser_evaluate` / `browser_run_code_unsafe` / `browser_file_upload` / `browser_network_request` fail-closed `DENY`, and enforced deterministic browser URL SSRF + DLP egress guards.
- **Verification:** `bash -n run_browser_mcp.sh`, `py_compile scripts/verify_browser_mcp.py`, `scripts/verify_browser_mcp.py` (25 tools over stdio, zero orphaned processes via `pgrep`), and `daemon` `ruff check` + `ruff format --check` + `pytest -v` (97 passed).

### Phase 3 Daemon Wiring, External Dry-Run & Phase 3 Closure (Task 3.4)

- **5-Server MCP Hub (`daemon/src/assistant_agent/mcp/hub.py`):** Wired `fedora_sys`, `dev_ops`, `web_search`, `files_rag`, and `browser` (`run_browser_mcp.sh` with `inherit_env=True` passing Wayland/D-Bus env), with `AsyncExitStack` cgroup teardown and `list_openai_tools(allowed_canonical_names=...)` filtering.
- **Daemon Outbound DLP & External Dry-Run (`daemon/src/assistant_agent/policy/engine.py`, `agent/orchestrator.py`):** Added `PolicyEngine.registered_tool_names()`, daemon-level DLP & SSRF guards for `web_search.*`, policy-filtered tool lists sent to the LLM, and `tool_supports_dry_run` branching so external Tier 1 tools (`@playwright/mcp`) never call `MCPHub.call_tool` before approval and receive exact original arguments without a `dry_run` key after approval.
- **`systemd --user` Unit (`infra/systemd/assistant-agent-daemon.service`):** Added `assistant-agent-searxng.service` to `After=`/`Wants=` and bumped `MemoryHigh=3G`, `MemoryMax=5G`.
- **Verification:**
  - Stage 1: `daemon` `ruff check` + `ruff format --check` + `pytest -v` (118 passed), `py_compile scripts/verify_phase3_e2e.py`, and `systemd-analyze --user verify infra/systemd/assistant-agent-daemon.service`.
  - Stage 2: `systemctl --user daemon-reload && systemctl --user restart assistant-agent-daemon.service` -> `active (running)` with all 5 MCP child processes in cgroup; `ss -tlnp | grep 8787` (`127.0.0.1:8787`); `python3 scripts/verify_phase3_e2e.py` PASSED (`/health` showed `fedora_sys: 8`, `dev_ops: 8`, `web_search: 2`, `files_rag: 8`, `browser: 25`, live `web_search` + audit log passed, `/etc/hosts` paused `awaiting_approval` with metadata-only preview and denied cleanly); `systemctl --user stop` -> `stopped cleanly` -> `systemctl --user start` -> `active`.

---

## Phase 4 — KDE Wayland Native Tools, KRunner & Notifications

### MCP Server: `mcp_servers/kde_wayland` (Task 4.1)

- **Host CLI Preflight (Fedora 45 / KDE Plasma 6):** Confirmed `/usr/bin/wl-paste`, `/usr/bin/wl-copy`, `/usr/bin/wpctl`, `/usr/bin/spectacle`, `/usr/bin/powerprofilesctl`, `/usr/bin/kscreen-doctor`, and `/usr/bin/notify-send`; verified via `QT_QPA_PLATFORM=offscreen spectacle --help` that Plasma 6 `spectacle -d, --delay <delayMsec>` takes **milliseconds** (`delay_seconds * 1000`).
- **Package & Transport (`mcp_servers/kde_wayland/`):** Standalone Python 3.13+ `uv` package (`mcp==1.30.0` / `FastMCP("kde_wayland")` over stdio, `pydantic>=2.10`, `hatchling` build backend).
- **Security & Wayland Guards (`validators.py`, `tools.py`):** Zero X11 utilities, zero `shell=True` (positive `_ALLOWED_BINARIES` allowlist), zero-subprocess `dry_run=True` previews for all Tier 1 tools, `wl-copy` executed with `stdout=DEVNULL, stderr=DEVNULL` to avoid Wayland background-fork FD hangs, screenshots saved strictly inside `runtime/screenshots/shot_<YYYYMMDD_HHMMSS>_<shortid>.png` (`0700` dir mode + `Path.resolve()` containment check), and 8,000-char output truncation (`... [truncated]`).
- **8 Registered Tools & Policy Alignment (`server.py`, `daemon/src/assistant_agent/policy/engine.py`):**
  - Tier 0 (`AUTO_ALLOW`, `requires_dry_run=False`): `kde_wayland.audio_status`, `kde_wayland.display_and_session_info`, `kde_wayland.desktop_notify`.
  - Tier 1 (`REQUIRE_APPROVAL`, `requires_dry_run=True`, `tool_supports_dry_run=True`): `kde_wayland.clipboard_read`, `kde_wayland.clipboard_write`, `kde_wayland.screenshot_capture`, `kde_wayland.audio_set_control`, `kde_wayland.power_profile_set`.
- **Verification:** `mcp_servers/kde_wayland` `ruff check` + `ruff format --check` + `pytest -v` (11 passed: input validation, zero-subprocess `dry_run=True`, mocked `wl-copy` DEVNULL, mocked `wl-paste` empty/truncation, mocked Plasma 6 `spectacle`, mocked `wpctl`/`powerprofilesctl`/`kscreen-doctor`/`notify-send`, live read-only smoke test, and real MCP stdio test) and `daemon` `ruff check` + `ruff format --check` + `pytest -v` (126 passed).

### Daemon Wiring (`kde_wayland` 6th MCP Server) & Local Vision Pipeline (Task 4.2)

- **6th MCP Server (`daemon/src/assistant_agent/mcp/hub.py`):** Added `kde_wayland` (`mcp_servers/kde_wayland/.venv/bin/python -m mcp_kde_wayland.server`, `inherit_env=True` for Wayland/D-Bus/PipeWire env) to `default_server_specs()` under `AsyncExitStack` teardown.
- **Local Multimodal Vision (`daemon/src/assistant_agent/llm/client.py`, `vision/inspector.py`):** Added `LocalLLMClient.vision_completion(...)` targeting `127.0.0.1:8080/v1/chat/completions` (`vision` profile / `Qwen3.5-9B + mmproj`, 180s timeout, zero cloud fallbacks) and `VisionInspector.inspect_image(...)` (`.png`/`.jpg`/`.jpeg`/`.webp` magic-byte checks, 10 MiB limit, prompt bounds, metadata-only `dry_run=True` preview).
- **Policy, Orchestrator & FastAPI (`policy/engine.py`, `agent/orchestrator.py`, `api/schemas.py`, `api/app.py`):** Registered `vision.inspect_image` (Tier 0 `AUTO_ALLOW` inside `runtime/screenshots/` and `~/Documents|Downloads|Desktop`; Tier 1 `REQUIRE_APPROVAL` on elevated/sensitive paths; `DENY` on non-image/hard-denied paths), exposed `vision__inspect_image` in `AgentOrchestrator`, and added `POST /vision/inspect`.
- **Verification:**
  - Stage 1: `daemon` `ruff check` + `ruff format --check` + `pytest -v` (133 passed, including `test_vision.py`, `test_policy.py`, `test_orchestrator.py`, and `test_api.py`), `py_compile scripts/verify_phase4_vision_e2e.py`.
  - Stage 2: `systemctl --user restart assistant-agent-daemon.service` -> `active (running)` with all 6 MCP child processes in cgroup; `ss -tlnp | grep 8787` (`127.0.0.1:8787`); `python3 scripts/verify_phase4_vision_e2e.py` PASSED (`/health` showed `fedora_sys: 8`, `dev_ops: 8`, `web_search: 2`, `files_rag: 8`, `browser: 25`, `kde_wayland: 8`; `POST /vision/inspect` on synthetic red PNG returned `model_profile=vision` `"red"`; `kde_wayland.audio_status` executed & audited; `kde_wayland.clipboard_read` paused `awaiting_approval` with metadata-only preview and denied cleanly); `systemctl --user stop` -> `stopped cleanly` -> `systemctl --user start` -> `active`.

### KDE Plasma 6 KRunner D-Bus Runner (`clients/kde_krunner/`, Task 4.3)

- **Package & Loopback Client (`clients/kde_krunner/`):** Standalone Python 3.13+ `uv` package (`dbus-fast==5.2.0`, `httpx>=0.28`, `pydantic>=2.10`, `hatchling`) exposing `assistant-krunner = "kde_krunner.main:run"`, with `KRunnerConfig` enforcing loopback-only `daemon_base_url` (`http://127.0.0.1:8787`) and `DaemonClient.ask()` creating sessions and running `/sessions/{id}/chat`.
- **Plasma 6 `org.kde.krunner1` Service (`runner.py`, `main.py`):** Exports `org.assistantagent.KRunner` at `/KRunner` with pure keystroke `Match()` (`"ai"` / `"ai <prompt>"`, zero HTTP calls), `Actions()` (`open-console`, `run-primary`), and non-blocking `Run()` using `xdg-open` and `notify-send --` (`shell=False`, 400-char truncation).
- **Plugin & `systemd --user` Unit (`plasma-runner-assistant-agent.desktop`, `infra/systemd/assistant-agent-krunner.service`, `install-krunner-service.sh`):** Uses `X-Plasma-API=DBus2` verified against `libKF6Runner.so.6`, symlinked into `~/.local/share/krunner/dbusplugins/` and `~/.config/systemd/user/`.
- **Verification:**
  - Stage 1: `clients/kde_krunner` `ruff check` + `ruff format --check` + `pytest -v` (5 passed), `bash -n infra/systemd/install-krunner-service.sh`, and `systemd-analyze --user verify infra/systemd/assistant-agent-krunner.service`.
  - Stage 2: `./infra/systemd/install-krunner-service.sh`, `systemctl --user enable --now assistant-agent-krunner.service` -> `active (running)`, `busctl --user introspect org.assistantagent.KRunner /KRunner org.kde.krunner1` confirmed `.Actions`, `.Match`, `.Run`, `busctl --user call ... Match s "ai check battery"` returned `ask:7ec210d17f28` (`fast` + `run-primary`/`open-console` actions) and `open-console` with zero LLM calls, and `systemctl --user restart` -> `active`.

### KDE Plasma 6 System Tray, Interactive Notifications & Phase 4 Closure (`clients/kde_tray/`, Task 4.4)

- **Package & Loopback Client (`clients/kde_tray/`):** Standalone Python 3.13+ `uv` package (`dbus-fast==5.2.0`, `httpx>=0.28`, `pydantic>=2.10`, `hatchling`) exposing `assistant-tray = "kde_tray.main:run"`, with `TrayConfig` enforcing loopback-only `daemon_base_url` (`http://127.0.0.1:8787`) and `0.5..30.0`s polling.
- **Interactive Desktop Notifications (`notifications.py`):** `ApprovalNotificationManager` talks directly to `org.freedesktop.Notifications` over `dbus-fast`, sending persistent prompts (`approve` / `deny` / `open` actions, urgency `2` for Tier 2 `pkexec` / `1` for Tier 1, 300-char plain-text preview), preventing duplicate clicks, and calling `CloseNotification` when approvals are resolved externally.
- **Plasma 6 SNI & DBusMenu (`sni.py`, `app.py`, `main.py`):** Exports `org.kde.StatusNotifierItem` (`/StatusNotifierItem`) and `com.canonical.dbusmenu` (`/MenuBar`) on `org.assistantagent.Tray`, registers with `org.kde.StatusNotifierWatcher`, and updates `Status` (`Active` / `NeedsAttention`), `IconName` (`utilities-terminal` / `dialog-warning` / `network-offline`), and `ToolTip` via `TrayApp.poll_once()`.
- **`systemd --user` Unit (`infra/systemd/assistant-agent-tray.service`, `install-tray-service.sh`):** Symlinked into `~/.config/systemd/user/assistant-agent-tray.service` (`MemoryHigh=256M`, `MemoryMax=512M`, `NoNewPrivileges=yes`, `PrivateTmp=yes`).
- **Verification:**
  - Stage 1: `clients/kde_tray` `ruff check` + `ruff format --check` + `pytest -v` (6 passed), `bash -n infra/systemd/install-tray-service.sh`, and `systemd-analyze --user verify infra/systemd/assistant-agent-tray.service`.
  - Stage 2: `./infra/systemd/install-tray-service.sh`, `systemctl --user enable --now assistant-agent-tray.service` -> `active (running)`, `busctl --user introspect org.assistantagent.Tray /StatusNotifierItem org.kde.StatusNotifierItem` & `/MenuBar com.canonical.dbusmenu` confirmed (`Status="Active"`, `IconName="utilities-terminal"`, `ToolTip="Daemon: OK | LLM: OK | 6 MCPs | Pending: 0"`), `systemctl --user restart assistant-agent-tray.service` -> `active`, and `systemctl --user is-active` confirmed all 5 services (`llm`, `searxng`, `daemon`, `krunner`, `tray`) `active`.

---

## Phase 5 — Security Hardening, Voice & Reliability

### Localhost Bearer Auth, DNS-Rebinding Protection & Security Headers (Task 5.1)

- **Per-Install Loopback Token (`daemon/src/assistant_agent/config.py`, `api/auth.py`):** Added `token_path: Path = Path("runtime/daemon.token")` to `DaemonConfig` and `load_or_create_token()` generating a 32-byte `secrets.token_urlsafe(32)` token with `0600` file permissions and constant-time `hmac.compare_digest` verification.
- **DNS-Rebinding Guard, Security Headers & Auth (`daemon/src/assistant_agent/api/app.py`):**
  - Middleware rejects non-loopback `Host` (`127.0.0.1:<port>`, `localhost:<port>`, `[::1]:<port>`, `testserver`) and non-loopback `Origin` (`http://127.0.0.1:8787`, `http://localhost:8787`, `http://127.0.0.1:5173`, `http://localhost:5173`) with HTTP `403`, and sets `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, and `Referrer-Policy: no-referrer` on all HTTP responses.
  - Enforced `Authorization: Bearer <token>` on all mutating and sensitive read endpoints (`/sessions`, `/sessions/{id}/messages`, `/sessions/{id}/chat`, `/approvals`, `/approvals/{id}/resolve`, `/audit`, `/vision/inspect`) and `?token=<token>` / `Authorization: Bearer <token>` on `WS /ws/sessions/{id}` (closing invalid/missing connections with `4401`, forbidden host/origin with `4403`).
  - Kept `/health`, `/models`, `/`, and `/assets/*` public; `GET /` injects `<meta name="assistant-token" content="<token>" />` with `Cache-Control: no-store`.
- **Web UI & KDE Client Token Support (`web/src/lib/api.ts`, `clients/kde_krunner/`, `clients/kde_tray/`):** Web UI reads `meta[name="assistant-token"]` (or `VITE_DAEMON_TOKEN` / constructor override) and attaches `Authorization: Bearer <token>` and `?token=...` on WebSockets; KRunner and Tray clients read `runtime/daemon.token` and send `Authorization: Bearer <token>`.
- **Verification:**
  - Stage 1: `daemon` `ruff check` + `ruff format --check` + `pytest -v` (137 passed, including `test_auth.py` and `test_api.py`), `web` `pnpm typecheck && pnpm test --run && pnpm build` (12 passed), `clients/kde_krunner` `ruff` + `pytest -v` (5 passed), `clients/kde_tray` `ruff` + `pytest -v` (6 passed), `py_compile scripts/verify_full_stack_audit.py`.
  - Stage 2: `systemctl --user restart assistant-agent-daemon.service`, `stat -c "%a %n" runtime/daemon.token` -> `600 runtime/daemon.token`, `systemctl --user restart assistant-agent-krunner.service assistant-agent-tray.service`, all 5 `systemd --user` services `active`, `python3 scripts/verify_full_stack_audit.py` -> `FULL-STACK AUDIT PASSED.` (including `401` on unauthenticated `POST /sessions` & `GET /audit`, `403` on spoofed `Host`/`Origin`, all 6 MCP servers, Vision, and KDE D-Bus), and `busctl --user get-property org.assistantagent.Tray /StatusNotifierItem org.kde.StatusNotifierItem ToolTip` -> `Daemon: OK | LLM: OK | 6 MCPs | Pending: 0`.

### SQLite Online Backups, Retention Rotation & Runtime Hygiene (Task 5.2)

- **Playwright Output Pinning (`mcp_servers/browser/playwright-mcp.config.json`, `run_browser_mcp.sh`):** Pinned `"outputDir": "/home/shivam/Desktop/assistant-agent/runtime/browser-artifacts"` (verified against `@playwright/mcp` `config.d.ts`) and added `mkdir -p -m 0700` + `chmod 0700` in `run_browser_mcp.sh` so snapshots never land inside tracked `mcp_servers/browser/`.
- **On-Demand Runtime Maintenance CLI (`scripts/maintain_runtime.py`):** Python 3.13 stdlib-only CLI supporting `--runtime-dir <path>` and:
  - `backup [--keep 7]`: Performs online SQLite `VACUUM INTO` backups of present DBs (`assistant_agent.db`, `files_rag.db`) into `runtime/backups/backup_<YYYYMMDD_HHMMSSZ>/` (`0700` dir, `0600` `.db` and `manifest.json`), validates `PRAGMA integrity_check;`, records SHA-256 checksums, and rotates older `backup_*` directories.
  - `verify [--backup-dir <path>]`: Recomputes SHA-256 checksums (`hmac.compare_digest`), checks sizes against `manifest.json`, and runs `PRAGMA integrity_check;`.
  - `cleanup [--days 7] [--apply]`: Dry-run by default; prunes only old `screenshots/*.png`, `browser-artifacts/*`, and `workspace/<job_id>/` jobs whose `manifest.json` has `status` in `{"discarded", "restored"}`, preserving `staged`/`applied` jobs and protected runtime paths (`daemon.token`, `searxng/`, `browser-profile/`, `playwright-browsers/`).
  - `status`: Prints structured JSON summary of DB/WAL sizes, runtime directories, backup count/timestamp, and `daemon.token` permissions.
- **Verification:**
  - Stage 1: `py_compile scripts/maintain_runtime.py`, `bash -n mcp_servers/browser/run_browser_mcp.sh`, `ruff check` + `ruff format --check` on `scripts/maintain_runtime.py`, `daemon` `ruff` + `pytest -v` (142 passed, including `test_runtime_maintenance.py`), and live read-only `status` & dry-run `cleanup`.
  - Stage 2: `python3 scripts/maintain_runtime.py backup` + `verify` PASSED against live WAL DB (`backup_20261216_073750Z`, `integrity_check: ok`, `700` dirs / `600` files), `systemctl --user restart assistant-agent-daemon.service` -> `active`, `stat -c "%a %n" runtime/browser-artifacts` -> `700 runtime/browser-artifacts`, `curl -sS http://127.0.0.1:8787/health` confirmed `llm_reachable: true` and all 6 MCP servers connected, and `python3 scripts/maintain_runtime.py status` confirmed `backups.count: 1` and `daemon_token.mode: "0600"`.

### Web UI Polish, Session Rename/Delete, Audit Log Export & Local Vision Inspect Panel (Task 5.3)

- **Daemon Session CRUD & Favicon (`daemon/src/assistant_agent/storage/db.py`, `api/schemas.py`, `api/app.py`):** Added `rename_session()` and `delete_session()` (removes session, cascades `messages`, cleans up only `pending` approvals, and preserves all `audit_log` rows via `ON DELETE SET NULL`), bearer-protected `PATCH /sessions/{session_id}` & `DELETE /sessions/{session_id}`, and public `GET /favicon.ico` (`204 No Content`).
- **Web UI Polish, Export & Vision (`web/index.html`, `web/src/`):** Added inline SVG favicon, unique `id` & `name` attributes on every `input`/`select`/`textarea`, inline session Rename + 2-step Confirm/Cancel Delete in `Sidebar.tsx`, `exportAudit.ts` (JSON + RFC 4180 CSV with `=`/`+`/`-`/`@`/`\t`/`\r` formula-injection neutralization) with **Export JSON** / **Export CSV** in `AuditLogView.tsx`, and toggleable `VisionInspectPanel.tsx` (`POST /vision/inspect` + `"Capture & Inspect Screen"` composer prefill) in `ConsoleView.tsx`.
- **Verification:**
  - Stage 1: `daemon` `ruff check` + `ruff format --check` + `pytest -v` (143 passed), `web` `pnpm typecheck && pnpm test --run && pnpm build` (16 passed across `api.test.ts`, `exportAudit.test.ts`, `App.test.tsx`).
  - Stage 2: `systemctl --user restart assistant-agent-daemon.service` -> `active`, `curl -sS http://127.0.0.1:8787/health` -> `llm_reachable: true` + all 6 MCPs, `curl -s -i http://127.0.0.1:8787/favicon.ico` -> `HTTP/1.1 204 No Content`; live Chrome DevTools verification at `http://127.0.0.1:8787/` confirmed 0 console errors & 0 failed requests on hard reload, unique `id`/`name` on all form controls (5/5 Console, 4/4 Audit Log), new `fast` session creating `kde_wayland.audio_status` audit row (98 -> 99), inline rename to `"Temp Audit Test"` (`PATCH` 200), 2-step delete (`DELETE` 200) preserving all 99 `audit_log` rows, Vision panel `/etc/shadow` returning `403` policy denial + `"Capture & Inspect Screen"` composer prefill, and clean **Export JSON** / **Export CSV** triggers.

### Performance & Idle-Unload Tuning, `scripts/doctor.py` Diagnostics & Phase 5 Closure (Task 5.4)

- **`llama-swap` Idle-Unload Audit (`infra/llama-swap/config.yaml`):** Verified existing TTLs (`primary: 300`, `fast: 300`, `vision: 180`, `embed: 300`, exclusive `llm` swap group) already unload models cleanly on idle (`status.value == "unloaded"` on `127.0.0.1:8080/v1/models`); left untouched.
- **Single-Command Stack Diagnostic Tool (`scripts/doctor.py`):** Python 3.13 stdlib-only read-only CLI (`--json`, `--runtime-dir`, `--no-dbus`) checking `systemd_services`, `loopback_sockets` (`8080`, `8787`, `8888`), `daemon_health_and_auth` (6 MCPs, `0600` token, `401`/`200`), `llm_router`, `searxng`, `sqlite_and_backups` (read-only `PRAGMA quick_check;` + backup freshness), `host_resources` (`/proc/meminfo` + AMD DRM VRAM/GTT sysfs), and `kde_dbus` (KRunner + Tray).
- **Verification:**
  - Stage 1: `py_compile scripts/doctor.py`, `ruff check` + `ruff format --check` on `scripts/doctor.py`, `daemon` `ruff` + `pytest -v` (148 passed, including `test_doctor.py`), and live `python3 scripts/doctor.py` (`overall: PASS`, 8/8 checks).
  - Stage 2: Per-service `MemoryCurrent` confirmed lean client/daemon footprints (`assistant-agent-daemon.service`: `312.8 MiB`, `assistant-agent-searxng.service`: `80.3 MiB`, `assistant-agent-tray.service`: `27.1 MiB`, `assistant-agent-krunner.service`: `24.0 MiB`, with `assistant-agent-llm.service` at `11230.5 MiB` reclaimable GGUF page cache); `python3 scripts/maintain_runtime.py backup && python3 scripts/maintain_runtime.py verify` PASSED (`backup_20261216_080710Z`, `integrity_check: ok`); and `python3 scripts/doctor.py` exited `0` with `overall: PASS` across all 8 checks (`2 backup(s)`, `RAM 20.84/30.61 GiB free`, `VRAM 452.4/512.0 MiB (card1)`, `KRunner + Tray Active`).

---

## Phase 6 — Repo Docs, Modular Prompts, Reasoning/Traces & Console Overhaul

### Repo Docs, `fedora_sys.get_current_time`, Modular Prompts, Model Metadata, Reasoning/Traces & `/system/tools` (Task 6.1)

- **Tier 0 Time Tool & Policy (`mcp_servers/fedora_sys/tools.py`, `server.py`, `daemon/src/assistant_agent/policy/engine.py`, `scripts/verify_full_stack_audit.py`):** Added pure-stdlib `get_current_time()` (zero subprocess calls, 10 structured fields) and registered `fedora_sys.get_current_time` as `TIER_0_READ_ONLY` (`AUTO_ALLOW`); updated `EXPECTED_MCP_COUNTS["fedora_sys"]` from `8` to `9`.
- **Modular Static System Prompt & Profile Store (`daemon/src/assistant_agent/agent/prompts.py`, `storage/db.py`, `api/schemas.py`, `api/app.py`):** Added 4 static prompt sections (`persona`, `tool_guidance` with Clock & Live Truth / Search Discipline / Vision Delegation, `security_guardrails` with `warn_on_edit=True`, and `custom_instructions`) composed without dynamic timestamps, idempotent `PRAGMA table_info(messages)` migration (`reasoning_content`, `tool_trace_json`), `app_settings` table, and bearer-protected `/settings/prompts`, `/settings/prompts/reset`, and `/profile` endpoints.
- **Model Catalog, `reasoning_effort`, Reasoning Capture & Tool-Trace Persistence (`config.py`, `llm/client.py`, `agent/orchestrator.py`, `api/app.py`):** Enriched `ModelProfile` (`GPT-OSS (20B)`, `Ling 3.0 Tiny (7.9B)`, `Qwen 3.5 Vision (9B)`, `hidden_in_selector=True` on `primary_deep` alias mapping to `primary` with `high`), forwarded `chat_template_kwargs["reasoning_effort"]`, added `extract_reasoning_and_content()` (`reasoning_content`/`reasoning`/`<think>` extraction), persisted `reasoning_content` + `tool_trace_json`, emitted `reasoning_chunk` / `reasoning_done` / `tool_call_started` / `tool_call_finished` WS events, and added bearer-protected `GET /system/tools` (61 tools across 6 MCP servers + `vision`).
- **Repository Docs (`README.md`, `docs/runbook.md`):** Added grounded architecture overview, policy/security table, service/MCP/model reference, and operator runbook (service management, audits, online SQLite backup/verify/safe restore, token rotation, troubleshooting, and test suites).
- **Verification:**
  - Stage 1: `mcp_servers/fedora_sys` `ruff check` + `ruff format --check` + `pytest -v` (`31 passed`), `daemon` `ruff check` + `ruff format --check` + `pytest -v` (`156 passed`), and `python3 -m py_compile scripts/verify_full_stack_audit.py` exited `0`.
  - Stage 2: `systemctl --user restart assistant-agent-daemon.service` -> `active`; `GET /health` confirmed `llm_reachable: true` and `fedora_sys: 9` (60 MCP tools total); `GET /models` confirmed `short_label`, `parameter_size`, `supports_reasoning_effort`, and `hidden_in_selector: true` on `primary_deep`; `/settings/prompts`, `/profile`, and `/system/tools` returned `401` unauthenticated and `200` with bearer token (`61` total tools including `fedora_sys.get_current_time` as `tier_0_read_only` / `auto_allow`); live `primary` (`reasoning_effort: "low"`) turn on `"Search the web for today's date"` returned `2026-12-16` with `reasoning_content` (`31` chars) and `tool_trace` (`fedora_sys.get_current_time`, `completed`, `2ms`), cleaned up via `DELETE /sessions/{id}`; `python3 scripts/doctor.py` exited `0` (`overall: PASS`, 8/8 checks).

### Multi-Layer Local AI Memory Engine (`daemon/src/assistant_agent/memory/`, Task 6.2)

- **Local Embeddings Client (`daemon/src/assistant_agent/llm/client.py`):** Added `embed_texts(texts, model="embed")` targeting `127.0.0.1:8080/v1/embeddings` (`60.0s` timeout, zero cloud fallbacks).
- **SQLite Memory & FTS5 Schema (`daemon/src/assistant_agent/storage/db.py`):** Added idempotent `memories` (`ON DELETE SET NULL` on `session_id`) and `memories_fts` (`fts5(memory_id UNINDEXED, content, tags)`) tables plus `memory_enabled: True` in `DEFAULT_USER_PROFILE`.
- **DLP Guard & Hybrid Memory Engine (`daemon/src/assistant_agent/memory/dlp.py`, `store.py`, `__init__.py`):** Implemented `contains_secret` / `redact_secrets` (catching API keys, PEM blocks, Bearer tokens, credential assignments, and `daemon.token`) and `MemoryManager` (DLP reject on user/tool saves, auto-redact on episodic summaries, deduplication, live `embed` with FTS5-only fallback, sanitized FTS5 + cosine hybrid search, KV-cache-friendly turn-context injection, and `fast`-profile `summarize_session`).
- **Policy, Orchestrator & REST API (`policy/engine.py`, `agent/prompts.py`, `orchestrator.py`, `api/schemas.py`, `app.py`):** Registered `memory.search`, `memory.save`, `memory.forget` as `TIER_0_READ_ONLY` (`AUTO_ALLOW`), exposed them in `Orchestrator` and `GET /system/tools` (`"memory"` group), and added bearer-protected `GET /memories`, `POST /memories`, `PATCH /memories/{id}`, `DELETE /memories/{id}`, and `POST /sessions/{id}/summarize`.
- **Verification:**
  - Stage 1: `daemon` `ruff check` + `ruff format --check` + `pytest -v` (`165 passed` across 35 formatted files, including `test_memory.py`).
  - Stage 2: `systemctl --user restart assistant-agent-daemon.service` -> `active`; `GET /health` -> `llm_reachable: true` (60 MCP tools); `GET /system/tools` -> `total_tools: 64` including `memory` group (`memory.search`, `memory.save`, `memory.forget`); unauthenticated `GET`/`POST /memories` -> `401`; DLP `POST /memories` with fake API key -> `422`; live `POST /memories` -> `201` (`has_embedding: true` via local `embed`); `GET /memories?q=workstation+operating+system` -> `retrieval_mode: "hybrid"` (`score=0.7005`); `PATCH` & `DELETE` passed; live `fast` session + `POST /sessions/{id}/summarize` created `episodic` memory, `DELETE /sessions/{id}` preserved memory with `session_id: null`, and cleanup left `total: 0`; `python3 scripts/doctor.py` exited `0` (`overall: PASS`, 8/8 checks).

### Chat UX Overhaul & Direct Multimodal Vision Chat (Task 6.3)

- **Direct Multimodal Vision Chat Backend (`daemon/src/assistant_agent/config.py`, `storage/db.py`, `llm/client.py`, `agent/orchestrator.py`, `api/schemas.py`, `api/app.py`):** Added `uploads_dir` (`runtime/uploads`), idempotent `attachments_json` migration on `messages`, `build_multimodal_user_content()` and vision timeout handling, `_resolve_and_encode_vision_attachment()` (reusing Vision policy + magic-byte + 10 MiB checks), bearer-protected `POST /uploads/image` (`0700` dir, `0600` `<uuid4>.<ext>`) and `GET /uploads/image/{filename}` (strict UUID regex), and `attachments` + `reasoning_effort` forwarding on `POST /sessions/{id}/chat` and WS `user_message` / `chat`.
- **Web UI Chat UX Overhaul (`web/src/`):** Updated `types.ts`, `api.ts`, `Sidebar.tsx`, `ConsoleView.tsx`, `App.tsx`, and `styles.css`, and added `ThinkingDropdown.tsx` (closed by default with animated `Thinking...` pulse during streaming) and `ToolCallsDropdown.tsx` (closed-by-default `Tool Calls (N)` -> per-call dropdown -> nested `Requested Tool Call` and `Tool Output` dropdowns). Filtered `hidden_in_selector` (`primary_deep`), added dynamic `Low`/`Medium`/`High` Thinking selector for reasoning models, suppressed duplicate raw tool bubbles when structured `tool_trace` is present, and unlocked the Vision Image Attachment Bar (upload, clipboard paste, local path attach, chips, and authenticated thumbnails) when `Qwen 3.5 Vision (9B)` is active.
- **Verification:**
  - Stage 1: `daemon` `ruff check` + `ruff format --check` + `pytest -v` (`167 passed` across 36 formatted files, including `test_vision_chat.py`); `web` `pnpm typecheck && pnpm test --run && pnpm build` (`18 passed` across 3 test files, `vite build` emitted `dist/assets/index-CD9BF2hJ.js`).
  - Stage 2: `systemctl --user restart assistant-agent-daemon.service` -> `active`; `GET /health` -> `llm_reachable: true` (60 MCP tools); `GET /` confirmed serving `index-CD9BF2hJ.js`; unauthenticated `POST /uploads/image` -> `401`; authenticated `POST /uploads/image` -> `201` (`runtime/uploads` `0700`, file `0600`) and `GET /uploads/image/{filename}` -> `200`; live `Qwen 3.5 Vision (9B)` multimodal chat turn on 64x64 green PNG returned `"The dominant color is a bright, saturated lime green."` and cleaned up cleanly; `python3 scripts/doctor.py` exited `0` (`overall: PASS`, 8/8 checks). Live Chrome DevTools visual audit deferred to the combined Task 6.3 + Task 6.4 audit at the end of Task 6.4.
- **Task 6.4 — Sidebar Navigation Pages (`Profile`, `System`, `Settings`) & Combined Task 6.3 + 6.4 Visual Audit:**
  - Stage 1: `cd web && pnpm typecheck && pnpm test --run && pnpm build` -> `tsc --noEmit` 0 errors, `4 passed (4)` test files / `20 passed (20)` tests (`api.test.ts`, `App.test.tsx`, `Pages.test.tsx`, `PolicyBadge.test.tsx`), `vite build` emitted `dist/assets/index-BI9_5ukF.css` and `dist/assets/index-B9Mfyjx1.js`.
  - Stage 2: `systemctl --user restart assistant-agent-daemon.service` -> `active`; `GET /health` -> `llm_reachable: true` (60 MCP tools); `GET /` confirmed serving `index-B9Mfyjx1.js`. Combined Chrome DevTools visual & interactive audit (`ignoreCache: true`) at `http://127.0.0.1:8787/` passed all checks across all 5 views (`Console`, `Profile`, `System`, `Settings`, `Audit Log`):
    - Zero unexpected console errors, zero unexpected failed network requests (only intentional `POST /memories` -> `422` DLP test), and every visible `input`, `select`, and `textarea` across all 5 views verified to have a unique `id` and non-empty `name`.
    - Task 6.3 verified live: `primary_deep` hidden; `GPT-OSS (20B)`, `Ling 3.0 Tiny (7.9B)`, `Qwen 3.5 Vision (9B)` shown; `Thinking` selector (`Low`/`Medium`/`High`) visible for `GPT-OSS (20B)` and hidden for `fast`/`vision`; `Qwen 3.5 Vision (9B)` unlocks the Image Attachment Bar; live `GPT-OSS (20B)` (`Thinking: Low`) turn on `"What is today's current date and time?"` rendered closed-by-default `Thinking` and `Tool Calls (1)` dropdowns (`fedora_sys.get_current_time`, Tier 0, `6 ms`, nested `Requested Tool Call` and `Tool Output`) and reported `Wednesday, December 16 2026`; temporary session deleted cleanly.
    - Task 6.4 verified live: `ProfileView` rejected fake secret (`422` DLP guard), created `semantic` memory with `vector` embedding, matched via hybrid search (`hybrid (0.59)`), edited inline, and deleted via 2-step `Delete -> Confirm`; `SettingsView` rendered all 4 modular prompt boxes with `security_guardrails` locked behind the warning until `"I understand — Unlock Security Guardrails"` and re-locked cleanly, plus `"Preview Composed System Prompt"`; `SystemView` displayed `64` tools across `8` groups (`37` Tier 0, `21` Tier 1, `2` Tier 2, `4` Denied/Unregistered), local model cards, and live filtering.
  - `GET /memories` confirmed `total: 0`; `python3 scripts/doctor.py` exited `0` (`overall: PASS`, 8/8 checks).

---

## Phase 7 — Operator Maintenance, Prompt Hygiene & Ops Control Plane

### Fix Reflexive Greeting Tool Calls & Bearer-Protected `/ops/*` Maintenance Backend (Task 7.1)

- **Greeting Tool-Call Fix (`daemon/src/assistant_agent/agent/prompts.py`):** Diagnosed the live `runtime/assistant_agent.db` `"Hey"` turn (session `332a67a6-7552-44c5-8e7a-4fff2de7a064`) as a genuine backend `fedora_sys__get_current_time` call driven by the prior `"Always call fedora_sys.get_current_time..."` rule, and verified `web/src/App.tsx` / `ConsoleView.tsx` had no `liveToolTrace` state leak. Added the `"Only Call Tools When Needed"` rule to `tool_guidance` and tightened `fedora_sys.get_current_time` guidance to `ONLY` date/time/recency queries.
- **Runtime Maintenance Enhancements (`scripts/maintain_runtime.py`):** Added `runtime/uploads/` to `status` and `cleanup` (with read-only SQLite URI `messages.attachments_json` reference checking and `skipped_referenced_uploads` accounting plus rich item/category/protected-path metadata), and added `list_backups`, `delete_backup` (strictly validated against `^backup_\d{8}_\d{6}Z$`), and `list-backups` / `delete-backup` CLI subcommands.
- **Daemon Ops Service & `/ops/*` API (`daemon/src/assistant_agent/ops/`, `api/schemas.py`, `api/app.py`):** Added async `OpsService` (`asyncio.to_thread`, no `shell=True`, 5-unit `journalctl --user` allowlist, `memory.dlp.redact_secrets` log/audit scrubbing, SQLite `PRAGMA wal_checkpoint(TRUNCATE)`, and single-flight `asyncio.Lock` background audit runner) and 12 bearer-protected `/ops/*` routes with audit logging.
- **Verification:**
  - Stage 1: `python3 -m py_compile scripts/maintain_runtime.py` exited `0`; `daemon/.venv/bin/ruff check` + `format --check` on `scripts/maintain_runtime.py` passed; `cd daemon && .venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/pytest -v` passed (`175 passed` across 39 formatted files, including `test_ops.py`, `test_runtime_maintenance.py`, and `test_auth.py`).
  - Stage 2: `systemctl --user restart assistant-agent-daemon.service` -> `active`; `GET /health` -> `llm_reachable: true` and 6 MCP servers (`60` tools); live `"Hey"` turn (`primary`, `reasoning_effort: "low"`) returned `status: "completed"` with `tool_trace: []`, `tool_events: []`, and direct reply (`"Hey Shivam! How can I help you today?"`), followed by `DELETE /sessions/{id}`; unauthenticated `GET /ops/status` and `POST /ops/backups` returned `401`; authenticated `GET /ops/status` (`200`), `POST /ops/doctor` (`200`, `overall_status: "pass"`, `8` checks), `GET /ops/cleanup/preview?days=7` (`200`, `dry_run: true`), `POST /ops/sqlite/checkpoint` (`200`, `ok: true`, `busy: 0`, `wal_bytes_before: 65952` -> `wal_bytes_after: 0`), `GET /ops/logs/daemon?lines=15` (`200`, token-redacted) + `GET /ops/logs/sshd` (`400`), `GET /ops/audit/status` (`200`, `status: "idle"`), and live backup create (`backup_20261216_105534Z`) -> verify (`ok: true`, `integrity_check: ok`) -> invalid delete (`bad-name` -> `400`) -> delete (`deleted: true`, `remaining: 3`) all passed.

### Dedicated Operations Web UI Page & Live Chrome DevTools Audit (Task 7.2)

- **Operations API Client & Navigation (`web/src/types.ts`, `lib/api.ts`, `StatusBar.tsx`, `Sidebar.tsx`, `App.tsx`):** Added TypeScript interfaces matching all `Ops*` schemas, 12 bearer-authenticated `DaemonApiClient` methods, `ActiveView` `"operations"` support with active pill in `StatusBar`, and pinned sidebar navigation in exact order (**Profile**, **System**, **Operations**, **Settings**).
- **Operations Control Center (`web/src/components/OperationsView.tsx`, `styles.css`):** Implemented 6 cards covering Runtime Storage & SQLite WAL Checkpoint (`PRAGMA wal_checkpoint(TRUNCATE)`), Online SQLite Backup Manager (Create, Verify, 2-step Delete -> Confirm/Cancel), Runtime Cleanup Preview & 2-step Apply (`skipped_referenced_uploads`, category breakdown, Protected Runtime Paths), 8-check System Doctor Diagnostics (RAM/VRAM/GTT utilization bars + JSON export), single-flight Full-Stack E2E Audit Runner (2500ms polling with cleanup), and Read-Only Service Logs Viewer (`daemon`, `llm`, `searxng`, `krunner`, `tray` + Copy Logs).
- **Verification:**
  - Stage 1: `cd web && pnpm typecheck && pnpm test --run && pnpm build` -> `tsc --noEmit` 0 errors, `5 passed (5)` test files / `22 passed (22)` tests (`api.test.ts`, `App.test.tsx`, `Pages.test.tsx`, `OperationsView.test.tsx`, `exportAudit.test.ts`), `vite build` emitted `dist/assets/index-Dj-2cvbS.css` and `dist/assets/index-BquHHfyK.js`.
  - Stage 2: `systemctl --user restart assistant-agent-daemon.service` -> `active`; `GET /health` -> `llm_reachable: true` (6 MCPs, `60` tools); `GET /` confirmed serving `index-BquHHfyK.js`; live Chrome DevTools audit (`ignoreCache: true`) at `http://127.0.0.1:8787/` passed with `0` console errors and `0` failed network requests (`104/104` succeeded):
    - Verified sidebar order (**Profile**, **System**, **Operations**, **Settings**), unique `id`/`name` on all 4 Operations form controls, `daemon.token: 0600` + live storage sizes, **Checkpoint SQLite WAL** (`1.16 MiB` -> `0 B`), Backup Manager round-trip (`Create Backup Now` `backup_20261216_110527Z` -> `Verified OK (1 DB)` -> 2-step `Delete -> Confirm` reclaimed `248.3 KiB`), Cleanup dry-run preview (`Candidates: 0`, Protected Runtime Paths), **Run Doctor** (all 8 check cards + RAM/VRAM/GTT bars + **Export Diagnostics JSON**), Service Logs switch (`daemon` -> `llm`), and **Run Full-Stack Audit** (`Status: RUNNING` -> `Status: PASSED`, `Exit: 0`, `193.8s`, `Approvals: 0`).
  - `python3 scripts/doctor.py` exited `0` (`overall: WARN` — 7/8 `PASS`, `sqlite_and_backups` `WARN: 0 backups found in runtime/backups/`).

---

## Phase 8 — Qwen 3.5 Multimodal+Tools Upgrade & Agent Ergonomics

### Replace Ling 3.0 Tiny with Qwen 3.5 (4B) + mmproj, Upgrade Qwen 3.5 (9B) to 64K Multimodal + Tools, Unified Thinking Controls & Token Usage Capture (Task 8.1)

- **KV Cache Benchmark (`bf16` vs `q8_0`, Vulkan RADV on AMD Radeon 780M, `GGML_VK_VISIBLE_DEVICES=0`, `./bin/llama-bench -m models/Qwen3.5-4B-Uncensored-HauhauCS-Aggressive-Q8_0.gguf -ngl 99 -t 8 -fa 1 -p 512 -n 128 -r 1 -v`):**
  - `q8_0` (`-ctk q8_0 -ctv q8_0`): `pp512 = 348.83 tok/s`, `tg128 = 7.67 tok/s`, zero CPU fallback warnings.
  - `bf16` (`-ctk bf16 -ctv bf16`): `pp512 = 332.37 tok/s` (`-4.7%`), `tg128 = 7.52 tok/s` (`-2.0%`), zero CPU fallback warnings.
  - Selected `-ctk bf16 -ctv bf16` for both `fast` (`Qwen 3.5 4B`, `-c 32768`, `ttl: 600`) and `vision` (`Qwen 3.5 9B`, `-c 65536`, `ttl: 300`) in `infra/llama-swap/config.yaml` with `--mmproj`, `--jinja`, `--reasoning auto`, and `--reasoning-format deepseek`.
- **Daemon & Web UI (`daemon/`, `web/`, `README.md`):**
  - Extended `ModelProfile` / `ModelProfileSummary` with `thinking_mode`, `thinking_options`, `default_thinking`, and `context_window` (`GPT-OSS (20B)` `32768` `effort` `low|medium|high`, `Qwen 3.5 (4B)` `32768` `toggle` `off|on` + tools + vision, `Qwen 3.5 (9B)` `65536` `toggle` `off|on` + tools + vision; hidden `primary_deep` preserved).
  - Updated `LocalLLMClient` for per-mode thinking kwargs, Qwen 3.5 non-thinking vs thinking sampling presets, effort `max_tokens` scaling (`2048`/`4096`/`8192`), `vision_completion` forcing `reasoning_effort="off"`, and exact `prompt_tokens`/`completion_tokens`/`total_tokens` capture on `LLMResponse`.
  - Updated `AgentOrchestrator` to pass `tools` whenever `profile.supports_tools` is `True` (enabling multimodal + MCP/memory tools on both Qwen 3.5 4B & 9B) with zero prior `reasoning_content` history bloat; updated `ChatRequest` and WS validation to accept `low|medium|high|off|on`.
  - Unified Web UI Thinking selector (`Low`/`Medium`/`High` vs `Off`/`On`) with automatic model-switch reconciliation, Image Attachment Bar unlocked for both Qwen 3.5 4B & 9B, and `SystemView` context-window & thinking pills.
- **Verification:**
  - Stage 1: `cd daemon && .venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/pytest -v` (`176 passed` across 39 formatted files); `cd web && pnpm typecheck && pnpm test --run && pnpm build` (`5 passed (5)` / `22 passed (22)`, emitted `dist/assets/index-CKyCH-6I.js`).
  - Stage 2:
    - `systemctl --user restart assistant-agent-llm.service assistant-agent-daemon.service` -> both `active`; `GET /health` -> `ok` (`llm_reachable: true`, 6 MCPs / `60` tools); `GET /models` -> `GPT-OSS (20B)`, `Qwen 3.5 (4B)`, `Qwen 3.5 (9B)` + hidden `primary_deep`; `GET /` -> `index-CKyCH-6I.js`.
    - Live `Qwen 3.5 (4B)` (`fast`, `-c 32768`, `GTT 8201.1/24576.0 MiB`): `off` (`39.37s` cold load, `reasoning=None`, `"Four"`), `on` (`20.18s`, `reasoning_chars=226`, `"391"`), MCP `fedora_sys.get_current_time` (`10.11s`), direct blue PNG vision (`9.55s`, `"Blue"`, zero reload).
    - Live `Qwen 3.5 (9B)` (`vision`, `-c 65536`, `GTT 11826.2/24576.0 MiB`): `off` (`68.86s` swap + 64K ctx load, `reasoning=None`, `"4"`), `on` (`8.49s`, `reasoning_chars=73`, `"391"`), MCP `fedora_sys.get_current_time` (`81.29s`), direct blue PNG vision (`71.67s`, `"Blue"`).
    - Temp sessions and blue PNG upload deleted cleanly; deleted `models/Ling-3.0-tiny-abliterated-APEX-I-Quality.gguf` (`models/` now `24G`, 6 files).
    - `python3 scripts/doctor.py` exited `0` (`overall: WARN` — 7/8 `PASS`, `sqlite_and_backups` `WARN: 0 backups found in runtime/backups/`).

### Hot-Reloadable Root `skills/` Engine, Progressive Disclosure & `Skills` Page (Task 8.2)

- **Root `skills/` Registry & Starter Skill (`skills/README.md`, `skills/fedora-ops/SKILL.md`, `daemon/src/assistant_agent/skills/`):** Implemented a stdlib-only YAML frontmatter parser/serializer (`agentskills.io`-compatible, zero new deps) with strict kebab-case slug validation, malformed-skill isolation (`parse_error`), on-demand filesystem fingerprinting (`(relpath, mtime_ns, size)`) + `revision` counter for zero-restart hot reload, atomic CRUD, and traversal-guarded `read_reference` (`skills/<slug>/references/`, max 64 KiB UTF-8).
- **Policy, Prompts, Storage & `/skills*` API (`config.py`, `storage/db.py`, `policy/engine.py`, `agent/prompts.py`, `agent/orchestrator.py`, `api/schemas.py`, `api/app.py`):** Registered `skills.load` and `skills.read_resource` as Tier 0 `AUTO_ALLOW` and exposed `"skills"` in `GET /system/tools`; added compact `Available Skills` index to `compose_system_prompt`, idempotent `pinned_skills_json` migration on `sessions`, `active_skills` per-turn injection before the latest user message, and 7 bearer-protected `/skills*` endpoints with audit logging.
- **Dedicated `Skills` Sidebar Page (`web/src/components/SkillsView.tsx`, `Sidebar.tsx`, `StatusBar.tsx`, `App.tsx`, `types.ts`, `lib/api.ts`, `styles.css`):** Added `Skills` to the pinned sidebar in exact order (**Profile**, **Skills**, **System**, **Operations**, **Settings**) with header stats, **Rescan Folder**, search/status filtering, skill cards with enable/disable toggle, Create/Edit editor + **Load Starter Template**, and 2-step **Delete -> Confirm**.
- **Verification:**
  - Stage 1: `cd daemon && .venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/pytest -v` (`191 passed` across 42 formatted files, including `test_skills.py`); `cd web && pnpm typecheck && pnpm test --run && pnpm build` (`6 passed (6)` / `24 passed (24)`, including `SkillsView.test.tsx`, emitted `dist/assets/index-D1oenRAZ.js`).
  - Stage 2: `systemctl --user restart assistant-agent-daemon.service` -> `active`; `GET /health` -> `ok` (`llm_reachable: true`, 6 MCPs / `60` tools); `GET /` -> `index-D1oenRAZ.js`; `GET /system/tools` -> `total_tools: 66` including `"skills"` (`skills.load`, `skills.read_resource`); unauthenticated `GET`/`POST /skills` -> `401`; authenticated `GET /skills` -> `['fedora-ops']` (`revision: 1`, `enabled: 1`); zero-restart disk hot-reload test dropped `skills/temp-hotreload/SKILL.md` after creating a live session -> `GET /skills` immediately bumped `revision 1 -> 2` and listed `temp-hotreload`, and a live `Qwen 3.5 (4B)` (`fast`, `off`, `active_skills: ["temp-hotreload"]`) turn on that existing session returned `'HOTRELOAD-VERIFIED-82'` (`41.43s`); `PATCH /skills/temp-hotreload/toggle` (`enabled: false`) -> `200`, `DELETE /skills/temp-hotreload` -> `200` (removed from disk, only `fedora-ops` remains), temp session deleted; `python3 scripts/doctor.py` exited `0` (`overall: WARN` — 7/8 `PASS`, `sqlite_and_backups` `WARN: 0 backups found in runtime/backups/`). Live Chrome DevTools visual audit for `SkillsView` deferred to combined Phase 8 audit in Task 8.6.

### Zero-Impact Smart Context Compaction & Live Context Meter (Task 8.3)

- **Lossless Storage & 2-Stage Compaction Engine (`daemon/src/assistant_agent/storage/db.py`, `agent/compaction.py`):** Added `session_compactions` table (`ON DELETE CASCADE`, indexed on `(session_id, created_at)`) and idempotent `last_prompt_tokens` / `last_completion_tokens` / `last_context_window` columns on `sessions` without ever deleting raw rows from `messages`. Implemented Stage A `prune_bulky_tool_outputs` (1-line stubs for bulky old tool outputs outside the protected tail, preserving tool-call pairs) and Stage B `compact_session` (zero-model-swap summarization on the session's active loaded model with thinking forced `off`/`low`, 4-section Markdown handoff block, and `redact_secrets` DLP scrubbing).
- **Orchestrator, Auto-Compact & `/compact` API (`orchestrator.py`, `api/schemas.py`, `api/app.py`):** Updated `_build_openai_messages` to inject the latest compaction summary after the system prompt and slice strictly post-checkpoint messages; persisted exact server `prompt_tokens`/`completion_tokens` after each LLM call; added automatic compaction at `>=80%` fill (`75%` for thinking `on`/`high`), `/compact [focus]` interception on HTTP `/chat` and WS `user_message`/`chat` with `context_compacted` events and audit logging, and bearer-protected `GET /sessions/{id}`, `GET /sessions/{id}/context`, and `POST /sessions/{id}/compact`.
- **Web UI Context Meter & Collapsible Divider (`web/src/types.ts`, `lib/api.ts`, `App.tsx`, `ConsoleView.tsx`, `styles.css`):** Added live Context Meter pill (`<65%` green, `65–79%` amber, `>=80%` red), **Compact** button (`id="console-compact-btn"`), dismissible compaction banner, and closed-by-default collapsible horizontal compaction divider in the timeline while preserving all raw messages above it.
- **Verification:**
  - Stage 1: `cd daemon && .venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/pytest -v` (`197 passed` across 44 formatted files, including `test_compaction.py`); `cd web && pnpm typecheck && pnpm test --run && pnpm build` (`6 passed (6)` / `26 passed (26)`, emitted `dist/assets/index-u3LgEpaF.js`).
  - Stage 2: `systemctl --user restart assistant-agent-daemon.service` -> `active`; `GET /health` -> `ok` (`llm_reachable: true`, 6 MCPs / `60` tools); `GET /` -> `index-u3LgEpaF.js`; unauthenticated `GET /sessions/dummy/context` and `POST /sessions/dummy/compact` -> `401`; live 6-turn `Qwen 3.5 (4B)` (`fast`, `off`) session captured `prompt_tokens=11533` / `32768` (`fill_ratio=0.352`), on-demand `/compact preserve codename and staging port` (`21.24s`, zero model swap) condensed `4` older messages (`11533 -> 2533` tokens) preserving `TITAN-83` and `9412`, lossless check confirmed `12/12` raw messages intact + `compactions=1`, post-compaction recall turn (`6.13s`) accurately returned `'The project codename is **TITAN-83** and the staging port is **9412**.'`, and temp session/memory cleaned up; `python3 scripts/doctor.py` exited `0` (`overall: WARN` — 7/8 `PASS`, `sqlite_and_backups` `WARN: 0 backups found in runtime/backups/`). Live Chrome DevTools visual audit deferred to combined Phase 8 audit in Task 8.6.

### Shared Document Parser, Hot-Indexed Root `data/` Vault & `data.*` Tools (Task 8.4A)

- **Parser Stack & Root `data/` Vault (`.gitignore`, `data/.gitkeep`, `data/README.md`, `daemon/pyproject.toml`, `daemon/src/assistant_agent/documents/parser.py`):** Added `pymupdf4llm>=0.0.17`, `python-docx>=1.1`, and `openpyxl>=3.1` to `daemon/.venv`; configured `/data/*` gitignore rules preserving `data/.gitkeep` and `data/README.md`; built `parse_document` + `chunk_text` supporting PDF (`pymupdf4llm`), DOCX (`python-docx`), XLSX/XLSM (`openpyxl`), CSV/TSV, text/code/config files, and image dimensions with graceful `parse_error` isolation.
- **Hot-Synced `DataVault` (`config.py`, `storage/db.py`, `data_vault/store.py`):** Added `data_dir: Path = Path("data")`, SQLite `data_files` / `data_chunks` / `data_chunks_fts` tables, incremental `(mtime_ns, size_bytes)` hot-sync on `list_files`/`search`/`read_file`, hybrid FTS5 + local `embed` cosine search with graceful `fts_only` fallback, bounded `read_file`, atomic `save_upload` (25 MiB cap), `delete_file`, and strict path-traversal / symlink-escape / protected-file guards.
- **Tier 0 `data.*` Tools & `/data/*` API (`policy/engine.py`, `agent/prompts.py`, `agent/orchestrator.py`, `api/schemas.py`, `api/app.py`):** Registered Tier 0 `data.list`, `data.search`, and `data.read` (`"data"` group in `GET /system/tools`, `total_tools: 69`), added concise vault guidance to `tool_guidance`, and exposed 5 bearer-protected routes (`GET /data/files`, `GET /data/search`, `POST /data/reindex`, `POST /data/upload`, `DELETE /data/files/{rel_path:path}`).
- **Verification:**
  - Stage 1: `cd daemon && .venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/pytest -v` (`203 passed` across 49 formatted files, including `test_data_vault.py`, `test_policy.py`, `test_auth.py`, `test_prompts_and_reasoning.py`).
  - Stage 2: `systemctl --user restart assistant-agent-daemon.service` -> `active`; `GET /health` -> `ok` (`llm_reachable: true`, 6 MCPs / `60` tools); `GET /system/tools` -> `total_tools: 69` (`"data"` group: `data.list`, `data.search`, `data.read`); unauthenticated `GET /data/files`, `GET /data/search`, `POST /data/reindex`, `POST /data/upload`, `DELETE /data/files/test.md` -> `401`; `DELETE /data/files/README.md` & `DELETE /data/files/..%2Fdaemon.token` -> `400`; zero-restart disk drop of `data/pdfs/temp_stage2_vault.pdf` & `data/docs/temp_stage2_note.md` (`git status --short -u data/` showed only `data/.gitkeep` & `data/README.md`) -> `GET /data/files` hot-synced `total: 2` (`parse_error: null`), `GET /data/search?q=ORION-84A+budget+cap` returned `retrieval_mode: "hybrid"` with `pdfs/temp_stage2_vault.pdf` ranked top (`score: 0.6846`); `POST /data/upload` -> `201` & `DELETE` -> `200`; live `Qwen 3.5 (4B)` (`fast`, `off`, `61.57s`) invoked `data.search` and accurately cited `ORION-84A` and `$42,500`; disk cleanup automatically pruned SQLite to `total: 0` and temp session deleted (`200`); `python3 scripts/doctor.py` exited `0` (`overall: WARN` — 7/8 `PASS`, `sqlite_and_backups` `WARN: 0 backups found in runtime/backups/`).

### Per-Session Workspace Attachments, Safe GitHub Repo Cloning & Maintenance Reference Protection (Task 8.4B)

- **Workspace Storage & Assets Service (`daemon/src/assistant_agent/storage/db.py`, `daemon/src/assistant_agent/workspace/`):** Added `session_attachments`, `workspace_repos`, and `session_repos` tables (`ON DELETE CASCADE`) and CRUD helpers; implemented `WorkspaceAssetsService` for per-session file/image uploads (`runtime/workspace/attachments/<session_id>/`, `0700`/`0600`, `25 MiB` cap, parsed via `documents.parser.parse_document`) and safe GitHub repo cloning (`-c core.hooksPath=/dev/null`, `-c protocol.file.allow=never`, `120s` timeout, `500 MiB` cap, shallow `--depth 1 --single-branch` default, `403 private_repo_auth_required` gate when `allow_private_auth=False`, `unshallow_repo`, and `.gitignore`-aware `build_repo_tree` capped at `450` entries).
- **Orchestrator, APIs & Maintenance Protection (`orchestrator.py`, `api/schemas.py`, `api/app.py`, `scripts/maintain_runtime.py`):** Added `_build_workspace_context` injecting bounded extracted documents (`6,000` chars/file, `16,000` total), workspace image hints (`vision__inspect_image` when `supports_vision=False`), and attached repo trees before the latest user turn; added 10 bearer-protected `/sessions/*/workspace`, `/sessions/*/attachments/file`, `/workspace/attachments*`, `/workspace/repos*`, and `/sessions/*/repos/*` routes; updated `maintain_runtime.py` `cleanup` to preserve SQLite-referenced `runtime/workspace/attachments/` & `repos/` (`skipped_referenced_workspace_assets`).
- **Verification:**
  - Stage 1: `python3 -m py_compile scripts/maintain_runtime.py` + `ruff check`/`format --check` passed; `cd daemon && .venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/pytest -v` (`208 passed` across 52 formatted files, including `test_workspace_assets.py`, `test_auth.py`, `test_runtime_maintenance.py`).
  - Stage 2: `systemctl --user restart assistant-agent-daemon.service` -> `active`; `GET /health` -> `ok` (`llm_reachable: true`, 6 MCPs / `60` tools); unauthenticated workspace endpoints -> `401`; invalid/SSH URLs with `allow_private_auth: false` -> `400`; live `Qwen 3.5 (4B)` (`fast`, `off`) PDF upload (`stage2_spec.pdf`, `0o600`, `88.20s` turn) accurately recalled `NOVA-84B` and `99`, then deleted cleanly (`0` attachments); live shallow clone of `https://github.com/octocat/Hello-World` (`1.48s`, `branch=master`, `files=1`, `is_full_clone=False`) was protected by `GET /ops/cleanup/preview?days=0` (`skipped_referenced_workspace_assets=1`), recalled accurately by `Qwen 3.5 (4B)` (`41.41s`), upgraded via `POST /workspace/repos/{id}/unshallow` (`is_full_clone=True`), detached & deleted from disk (`total=0`), and temp session deleted (`200`); `python3 scripts/doctor.py` exited `0` (`overall: WARN` — 7/8 `PASS`, `sqlite_and_backups` `WARN: 0 backups found in runtime/backups/`).

### Unified Chat `+` Menu, GitHub Clone Modal & Operations Vault/Workspace Manager (Task 8.4C)

- **API Client & Types (`web/src/types.ts`, `web/src/lib/api.ts`):** Added TypeScript interfaces matching all Task 8.4A/8.4B `data/` Vault and Workspace schemas; extended `DaemonApiError` with structured `code` (e.g., `private_repo_auth_required` on HTTP `403`); added `requestMultipart` and 15 bearer-authenticated methods (`listDataFiles`, `searchDataVault`, `reindexDataVault`, `uploadDataFile`, `deleteDataFile`, `getSessionWorkspace`, `uploadSessionFile`, `deleteSessionAttachment`, `listWorkspaceAttachments`, `deleteWorkspaceAttachment`, `listWorkspaceRepos`, `cloneWorkspaceRepo`, `unshallowWorkspaceRepo`, `detachSessionRepo`, `deleteWorkspaceRepo`).
- **Unified Chat `+` Menu, Clone Modal & Session Chips (`GitHubCloneModal.tsx`, `ConsoleView.tsx`, `App.tsx`, `styles.css`):** Added `#console-plus-menu-btn` (`+`) across all models (`GPT-OSS (20B)`, `Qwen 3.5 (4B)`, `Qwen 3.5 (9B)`) for workspace file upload, image attachment (multimodal staging on vision models, session workspace upload on `GPT-OSS`), and GitHub repo cloning; built `GitHubCloneModal` with explicit destination/safety banner, shallow vs. full selector, unchecked private-auth checkbox, and one-click `Enable Private Auth & Retry Clone` on `403 private_repo_auth_required`; added session workspace chips with 2-step delete, expandable `.gitignore`-aware file tree drawer, `Full Clone` (`unshallow`), and `Detach`.
- **Operations Page Vault & Workspace Manager (`OperationsView.tsx`):** Added **Personal `data/` Knowledge Vault** card (category pills, **Reindex Vault**, folder-targeted upload, search filter, 2-step delete) and **Workspace Attachments & Cloned Repositories** card (cross-session attachment cleanup, repo tree viewer, **Upgrade to Full Clone**, 2-step delete).
- **Verification:**
  - Stage 1: `cd web && pnpm typecheck && pnpm test --run && pnpm build` -> `tsc --noEmit` 0 errors, `7 passed (7)` test files / `29 passed (29)` tests (including `WorkspaceUi.test.tsx`, `OperationsView.test.tsx`, `api.test.ts`), `vite build` emitted `dist/assets/index-B4daAt--.css` and `dist/assets/index-C8vyApdJ.js`.
  - Stage 2: `systemctl --user restart assistant-agent-daemon.service` -> `active`; `GET /health` -> `ok` (`llm_reachable: true`, 6 MCPs / `60` tools); `GET /` confirmed serving `/assets/index-C8vyApdJ.js` and `/assets/index-B4daAt--.css`; authenticated `GET /data/files` (`200`, `total: 0`), `GET /workspace/attachments` (`200`, `total: 0`), and `GET /workspace/repos` (`200`, `total: 0`); `python3 scripts/doctor.py` exited `0` (`overall: WARN` — 7/8 `PASS`, `sqlite_and_backups` `WARN: 0 backups found in runtime/backups/`). Combined live Chrome DevTools visual audit deferred to Task 8.6.

### Plug-and-Play `@` Connectors & Session Skill Pinning (Task 8.5A)

- **Connector Registry & Turn Resolvers (`daemon/src/assistant_agent/connectors/`):** Built `ConnectorRegistry` auto-discovering live connected MCP servers (`kind="mcp"`) alongside 6 built-in smart connectors (`@data`, `@memory`, `@web`, `@file:<path>`, `@git`, `@screen`) and built-in `/compact` command metadata; implemented `resolve_connectors(...)` with `@file:<path>` `PolicyEngine` + allowed-root + sensitive-filename/symlink + `redact_secrets` DLP checks, read-only `@git` snapshot (`status`/`diff --stat`/`log -n 5`, no `shell=True`, `10s` timeout), and `@screen` (`kde_wayland.screenshot_capture` attaching PNG directly on vision models or generating `[Connector @screen Visual Summary]` via `vision_inspector` on text-only models).
- **Session Skill Pinning & APIs (`storage/db.py`, `agent/orchestrator.py`, `api/schemas.py`, `api/app.py`):** Added `parse_pinned_skills_json`, `get_session_pinned_skills`, and `update_session_pinned_skills`; exposed `GET /connectors`, `PATCH /sessions/{id}/skills` (slug + `SkillRegistry` validation, audit logged), `pinned_skills` on `SessionResponse` / `SessionDetailResponse`, and `connectors` + `connector_warnings` on HTTP `/chat` and WebSocket turns.
- **Verification:**
  - Stage 1: `cd daemon && .venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/pytest -v` (`211 passed` across 55 formatted files, including `test_connectors.py` and `test_auth.py`).
  - Stage 2: `systemctl --user restart assistant-agent-daemon.service` -> `active`; `GET /health` -> `ok` (`llm_reachable: true`, 6 MCPs / `60` tools); unauthenticated `GET /connectors` & `PATCH /sessions/dummy/skills` -> `401`; authenticated `GET /connectors` -> `total: 12` (`mcp_count: 6`, `builtin_count: 6`) + `/compact`; `PATCH /sessions/{id}/skills` rejected `../evil` (`400`), persisted `["fedora-ops"]` (`200`), and verified in `GET /sessions/{id}`; live `Qwen 3.5 (4B)` (`fast`, `off`, `84.33s`) turn with `connectors: ["file:README.md", "file:runtime/daemon.token", "git"]` blocked `runtime/daemon.token` (`['@file:runtime/daemon.token blocked by policy: sensitive filename (*token*)']`), leaked zero secrets, and accurately reported the README models and `main` branch; temp session deleted (`200`); `python3 scripts/doctor.py` exited `0` (`overall: WARN` — 7/8 `PASS`, `sqlite_and_backups` `WARN: 0 backups found in runtime/backups/`).

### Keyboard-Navigable `/` & `@` Autocomplete, Composer Chips & Skill Pinning UI (Task 8.5B)

- **API Types, Client & WebSocket Integration (`web/src/types.ts`, `web/src/lib/api.ts`, `web/src/App.tsx`):** Added `ConnectorItem`, `SlashCommandItem`, `ConnectorsResponse`, `SessionSkillsResponse`, `pinned_skills` on `SessionResponse`, `active_skills`/`connectors`/`connector_warnings` on HTTP `/chat` and WS turns, plus `getConnectors()` (`GET /connectors`) and `updateSessionPinnedSkills()` (`PATCH /sessions/{id}/skills`).
- **Autocomplete Popover, Composer Chips & Pinning (`web/src/components/ComposerAutocomplete.tsx`, `web/src/components/ConsoleView.tsx`, `web/src/styles.css`):** Built keyboard-navigable (`ArrowDown`/`ArrowUp`/`Tab`/`Enter`/`Escape`) `/` (commands + enabled skills) and `@` (auto-discovered MCP & built-in connectors) popovers with inline `@file:<path>` chip extraction, `#console-slash-trigger-btn` / `#console-at-trigger-btn` toolbar triggers, pinned vs. per-turn skill/connector chips with one-click Pin/Unpin, and dismissible `connector_warnings` banner.
- **Verification:**
  - Stage 1: `cd web && pnpm typecheck && pnpm test --run && pnpm build` -> `tsc --noEmit` 0 errors, `Test Files 8 passed (8)`, `Tests 31 passed (31)` (including `api.test.ts` and `ComposerAutocomplete.test.tsx`), `vite build` emitted `dist/index.html` (`0.76 kB`), `dist/assets/index-CuolJalc.css` (`30.39 kB`), `dist/assets/index-BjDgi-M7.js` (`363.05 kB`).
  - Stage 2: `systemctl --user restart assistant-agent-daemon.service` -> `active`; `GET /health` -> `ok` (`llm_reachable: true`, 6 MCPs); `GET /` confirmed serving `/assets/index-BjDgi-M7.js` and `/assets/index-CuolJalc.css`; authenticated `GET /connectors` -> `200` (`total=12`, `mcp_count=6`, `builtin_count=6`, `commands=['/compact']`); authenticated `GET /skills` -> `200` (`total=9`, `enabled_count=9`, `fedora-ops enabled=True`); `python3 scripts/doctor.py` exited `0` (`overall: WARN` — 7/8 `PASS`, `sqlite_and_backups` `WARN: 0 backups found in runtime/backups/`). Combined live Chrome DevTools visual audit deferred to Task 8.6.
