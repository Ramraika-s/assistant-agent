# Architecture — `assistant-agent`

## 1. Mission & Target Host

`assistant-agent` is a self-contained, local-first AI agent daemon for **Fedora Linux 45** and **KDE Plasma 6 (Wayland)** built on a Hub-and-Spoke architecture.

- **Hardware:** HP EliteBook 845 14-inch G11 — AMD Ryzen 7 8840HS (Zen 4, 8C/16T, AVX-512) + Radeon 780M (`gfx1103`, RDNA3), 32 GiB unified RAM (~30.6 GiB usable).
- **OS & Desktop:** Fedora Linux 45 (`fc45.x86_64`), SELinux enforcing, `dnf5`, `systemd --user`, rootless Podman, KDE Plasma 6.8+ on **Wayland** (Qt 6, Frameworks 6, PipeWire, D-Bus, Polkit).

---

## 2. System Overview

```text
+-----------------------------------------------------------------------------+
| Thin Clients (Loopback HTTP/WS & D-Bus)                                     |
|   - Local Web UI (web/, http://127.0.0.1:8787/)                             |
|       Console | Profile | Skills | MCPs | APIs | Browser | Workspace |      |
|       Activity | System | Operations | Settings                             |
|   - Local IPC Socket (runtime/ipc/assistant-agent.sock, SO_PEERCRED)        |
|   - KDE KRunner D-Bus (clients/kde_krunner/, org.assistantagent.KRunner)    |
|   - KDE StatusNotifier Tray & Notifications (clients/kde_tray/)             |
+--------------------------------------+--------------------------------------+
                                       | 127.0.0.1:8787 (Bearer + Host/Origin)
                                       v
+-----------------------------------------------------------------------------+
| Core Daemon, Orchestrator & Policy Gatekeeper (daemon/, FastAPI + WS)       |
|   - RunManager (per-pool locking, stop/reattach, edit/regenerate/branch)    |
|   - AgentOrchestrator (Solo / Orchestrator subagents) + PolicyEngine (T0-T4)|
|   - Built-ins: BrowserService, WebLlmDriver, CloudRouter, VisionInspector,  |
|                MemoryManager, DataVault, SkillsRegistry, ConnectorRegistry  |
|   - SQLite WAL Storage (runtime/assistant_agent.db)                         |
+-------------------+-----------------------------------+---------------------+
                    | 127.0.0.1:8080                    | stdio MCP / local CLI
                    v                                   v
+-----------------------------------+   +-------------------------------------+
| Local Inference Router            |   | 8 Managed MCP Servers + Custom MCPs |
|   - llama-swap (on-demand load    |   | Core (6):                           |
|     & TTL idle unload)            |   |   - fedora_sys   (9 tools)          |
|   - llama-server (source-built    |   |   - dev_ops      (8 tools)          |
|     Vulkan RADV + Zen 4 LTO,      |   |   - web_search   (2 tools ->        |
|     ./bin/)                       |   |       SearXNG 127.0.0.1:8888)       |
+-----------------------------------+   |   - files_rag    (8 tools)          |
                                        |   - coding       (10 tools, Rust    |
+-----------------------------------+   |       ./bin/assistant-code + bwrap) |
| Unified Browser & Web-LLM Engine  |   |   - kde_wayland  (8 tools)          |
|   - runtime/tools/agent-browser   |   | Opt-In Multi-Account (2):           |
|   - System Google Chrome          |   |   - google       (12 tools)         |
|     (/usr/bin/google-chrome-stable|   |   - github       (12 tools)         |
+-----------------------------------+   | Custom Declarative:                 |
                                        |   - runtime/custom_mcps.json        |
                                        +-------------------------------------+
```

### Core Layers & Services

1. **Local Inference Engine (`127.0.0.1:8080`, `infra/llama-swap/config.yaml`):**
   - `llama-server` built from source in `./llama.cpp` with Vulkan `RADV`, `-DGGML_NATIVE=ON`, and `-DGGML_LTO=ON`, symlinked under `./bin/`.
   - `llama-swap` (`assistant-agent-llm.service`) loads models on demand and unloads after idle TTL:
     - `primary`: `gpt-oss-20b-Derestricted-MXFP4_MOE.gguf` (`20B`, `32768` ctx, `300s` TTL, tools + `reasoning_effort` `low|medium|high`, `supports_parallel_tool_calls=False`). Legacy `primary_deep` maps here with `high`.
     - `fast`: `Qwen3.5-4B-Uncensored-HauhauCS-Aggressive-Q8_0.gguf` + `mmproj` (`4B`, `32768` ctx, `600s` TTL, multimodal + tools + thinking toggle `off|on`).
     - `vision`: `Qwen3.5-9B-Uncensored-HauhauCS-Aggressive-Q6_K.gguf` + `mmproj` (`9B`, `65536` ctx, `300s` TTL, multimodal + tools + thinking toggle; also powers `VisionInspector`).
     - `embed`: `nomic-embed-text-v1.5.Q8_0.gguf` (`768`-dim, `8192` ctx, `300s` TTL, non-exclusive embeddings for `files_rag` and `memory`).

2. **Core Daemon & Policy Gatekeeper (`127.0.0.1:8787`, `daemon/src/assistant_agent/`):**
   - Python 3.13+ (`uv`) FastAPI + WebSocket server (`assistant-agent-daemon.service`).
   - `RunManager` (`agent/runs.py`) decouples turns from HTTP/WS disconnects, enforces single-active-run locking on `local_gpu` while permitting concurrent cloud runs, publishes live run events through the unified `EventBus` (`api/event_bus.py`), and supports stop, WebSocket `run_snapshot` reattach (with `event_id` replay deduplication), edit, regenerate, and branch.
   - `EventBus` (`api/event_bus.py`) provides typed global (`session_created`, `session_updated`, `session_deleted`, `approval_required`, `approval_resolved`, `coding_pending_changes_updated`, `orchestrator_settings_updated`) and session-scoped async pub/sub with monotonic `event_id` sequencing, single-dispatch deduplication across overlapping global + session subscriptions, and bounded non-blocking queues for slow-consumer isolation.
   - `AgentOrchestrator` (`agent/orchestrator.py`) supports `solo` and `orchestrator` modes (`SubagentExecutor`, `max_parallel_subagents = 4`, `max_depth = 1`, surgical batch approval barrier), dynamic `tools.activate` discovery, lossless `/compact` checkpoints, and `<tool_call>` XML recovery.
   - **Modular Prompt Library & Option B Guardrails (`prompts/`, `agent/prompt_registry.py`, `agent/prompts.py`):** All 27 prompt files under `prompts/{core,modes,workers,namespaces}/*.md` (`core`: 4, `modes`: 3, `workers`: 8, `namespaces`: 12) are hot-reloaded by `PromptRegistry` with `(mtime_ns, size)` caching, silent `None` for custom third-party MCP namespaces, and minimal emergency fallbacks. `resolve_prompt_target()` selects `full`/`compact` tiers and `flat`/`markdown`/`xml` wrapper framing (`fast`/`vision`: `compact`/`flat`; `primary`/`primary_deep` & OpenAI-compat cloud/`@web_llm`: `full`/`markdown`; Anthropic adapter & Claude-on-OpenRouter: `full`/`xml`) while gating `{{tool_call_parallelism_rule}}` by `supports_parallel_tool_calls`. The static core prefix stays strictly byte-identical across turns and `primary` ↔ `primary_deep` for KV caching; the dynamic suffix appends display name, core memories, reference skills, active `mode_*` + `Runtime Context` (`workspace_path`, `coding_mode`, `permission_mode`, `sandbox_network`), `orchestrator_coordinator`, priority connectors, sorted toolset catalog, and active `namespace_*` micro-rules. All 8 worker prompts (`orchestrator_coordinator`, `subagent_worker`, `browser_subagent`, `compaction`, `commit_message`, `cloud_consultant`, `memory_summarizer`, `vision_inspector`) resolve through `PromptRegistry` + tier-aware SQLite overrides (`prompt_sections`, normalized as `{key: {"full"?: str, "compact"?: str}}` with legacy flat string read-compat). Option B guardrails enforce a compact-tier LRU active-namespace cap (`max(2, len(pinned))`, protecting `@connector` tags and `coding` in IDE/`Code`/`Plan` mode) and global canonical-path `read_files_in_session` tracking before `coding__code_edit` (short-circuiting unread existing files with `read_before_edit_required`, clearing on compaction/revert/checkpoint-restore, and keeping isolated sets per subagent). Turn 1 automatically pre-activates the `coding` namespace when `client_source == "ide"`, a session `workspace_path` is attached, or `coding_mode` is `"code"`/`"plan"` (keeping unbound Web `Ask` chats lean). Unregistered/unprefixed tool calls still fail closed (`ok: false`, `policy_denied: true`) while emitting actionable hints pointing to `tools__activate(servers=['<ns>'])` or the fully qualified wire name.
   - **Workspace `AGENTS.md` & Repo-Scoped Skills (`skills/workspace_context.py`, `skills/registry.py`, `api/routers/settings.py`):** Loads strictly `<workspace>/AGENTS.md` (mtime-cached, Option A budget: `6,000` chars `compact` / `20,000` chars `full` verbatim; complete fence-aware `#`/`##`/`###` + `Preamble` heading & line-range map above budget with `coding__code_read` instruction and heading-less EOF summary; injected exclusively in the Dynamic Suffix right after `Runtime Context`, subordinate to `security_guardrails`, preserving KV-cache static-core byte identity). Discovers `<workspace>/.assistant-agent/skills/{slug}/SKILL.md` into immutable per-session/per-turn `MergedSkillsView` instances without mutating global `SkillRegistry`, enforcing **system-wins** collision precedence with structured `skill_name_collision` warnings (logged once per mtime change). Enforces `sessions.workspace_trusted` (`DEFAULT 1`, overridable on `POST/PATCH /sessions`, `POST /sessions/{id}/chat`, WS `chat`, and `GET /skills` / `GET /skills/{slug}` query params), strict `realpath` containment + Protected Blocklist checks (blocking escaping symlinks with `agents_md_blocked_symlink` / `skill_blocked_symlink`), generalized read-only `skills__load` / `skills__read_resource` (`references/`, `scripts/`, sibling `.md`/text files, `64 KB` cap, binary rejection; `scripts/` are never executed implicitly), `SubagentExecutor` parity, and Cloud DLP scrubbing. Surfaced across Web UI and VSCodium via shared `@assistant-agent/ui` primitives: `AgentsMdPill` (`full` / `heading_map` / `skipped_untrusted` / `blocked`), `SkillSourceBadge` (`System` vs `Workspace` + resource file counts/tooltips), and deduplicated dismissible `WorkspaceWarningsBanner` (`skill_name_collision`, `skill_blocked_symlink`, `agents_md_blocked_symlink`, `workspace_untrusted`).
   - Built-in daemon namespaces (`_RESERVED_BUILTIN_SERVERS` in `policy/engine.py`): `browser` (8 tools), `vision` (`vision.inspect_image`), `memory` (`memory.search`, `memory.save`, `memory.forget`), `skills` (`skills.load`, `skills.read_resource`), `data` (`data.list`, `data.search`, `data.read`), `tools` (`tools.activate`), `subagent` (`subagent.delegate`), and `cloud` (`cloud.consult`, `cloud.status`).
   - Persists sessions (including exact canonical `last_model_id` for local, `cloud:*`, and `web_llm[:site]` targets, exposed alongside computed `last_model_available` with zero silent provider fallback), messages, approvals, audit/activity ledger, subagent batches, memories, `data/` vault index, cloud usage logs, and `browser_domain_history` in SQLite WAL (`runtime/assistant_agent.db`).

3. **Stdio MCP Tool Servers & Strict Schema Normalization (`daemon/src/assistant_agent/mcp/hub.py`, `mcp_servers/`, `crates/`):**
   - **Centralized Strict JSON Schema Normalizer (`normalize_tool_input_schema` in `mcp/hub.py`):** Applied to all discovered MCP tools and all 21 daemon built-ins (`_builtin_tool()` in `agent/orchestrator.py`). Inlines local `#/$defs/...` and `#/definitions/...` references (dropping `$defs`/`definitions`), flattens Pydantic v2 nullable `anyOf` (including `Literal[...] | None` into flat top-level `"enum"` + `"type"` while keeping non-nullable unions), and enforces `type: "object"`, `properties: {}`, and `additionalProperties: false` while preserving explicit dict `additionalProperties` maps. All 7 Python MCP servers declare `Annotated[..., Field(description=...)]` and `Literal[...]` enums matching exact validator allowlists (`web_search.categories` stays `str` documenting allowed categories), and every tool description stays concise (`<= 450` chars, test ceiling `<= 500`) with `When NOT to Use` boundaries.
   - **Core always-on (6):**
     - `fedora_sys` (`9` tools): `systemd`, `journalctl`, `dnf5`, disk, system health, time.
     - `dev_ops` (`8` tools): `git` read/commit and rootless Podman inspection/containers/sandbox.
     - `web_search` (`2` tools): `web_search`, `fetch_page` backed by rootless Podman SearXNG (`127.0.0.1:8888`, `assistant-agent-searxng.service`) with outbound DLP and SSRF guards.
     - `files_rag` (`8` tools): allowlisted directory listing/reading/search, SQLite FTS5 + `sqlite-vec` RAG, and Copy-on-Write workspace staging under `runtime/workspace/`.
     - `coding` (`10` tools, Rust `./bin/assistant-code`): symlink-safe file/search ops, sandboxed command execution, and background process controls under rootless `bubblewrap`.
     - `kde_wayland` (`8` tools): PipeWire audio, Wayland display/session info, `notify-send`, `wl-clipboard`, `spectacle` screenshots (`runtime/screenshots/`), and `powerprofilesctl`.
   - **Opt-in multi-account external connectors (2):**
     - `google` (`12` tools, `mcp_servers/google_workspace/`): Gmail, Calendar, Drive with loopback PKCE OAuth (`runtime/credentials/google_accounts.json`).
     - `github` (`12` tools, `mcp_servers/github_mcp/`): repos, issues, PRs, CI runs (`runtime/credentials/github_accounts.json`).
   - **Custom stdio MCPs:** Declaratively configured in `runtime/custom_mcps.json` (`CustomMcpRegistry`), fault-isolated on startup/reload, defaulting to `tier_1_local_write` and `untrusted_output=True`.

4. **Thin Clients:**
   - **Local Web UI (`web/`, `http://127.0.0.1:8787/`):** React + TypeScript SPA featuring **Console** (with `ModelPicker` including `@web_llm`, `Plan`/`Ask`/`Code` & `Individual`/`Orchestrator` & Active Workspace pills, `{label} (missing)` pill + dismissible missing-workspace banner with **Pick Folder**/**Detach Workspace** when `workspace_exists === false`, `AgentsMdPill` & deduplicated `WorkspaceWarningsBanner`, `@` / `/` autocomplete with `System`/`Workspace` `SkillSourceBadge` & capped resource previews, `usePopoverClamp` viewport/overflow-escape clamping for composer popovers with `Turbo`-locked `Auto-apply file edits` toggle and image-only placeholder, ref-stabilized global `/ws/events` session sync + `404` pruning, folded `Tool Calls` with failure count badge, `SubagentBatchPanel`, `ApprovalDeck` incl. 4-choice coding cards, inline `PendingChangesCard`, GFM Markdown + local KaTeX, live speech dictation, and browser step/checkpoint controls) plus 10 workspace pages: **Profile**, **Skills**, **MCPs**, **APIs**, **Browser**, **Workspace**, **Activity**, **System**, **Operations**, and **Settings**.
   - **VSCodium IDE Extension (`clients/vscode-extension/`, `assistant-local.assistant-ide-agent`):** Sidebar Agent Panel reusing `@assistant-agent/ui` (`AgentsMdPill`, `SkillSourceBadge`, `WorkspaceWarningsBanner`, `usePopoverClamp` narrow-sidebar clamping) over the local UDS IPC socket with a single native view-title `+` action (no duplicate webview `+`); defaults new chats on valid trusted workspaces to `coding_mode: "code"` (`"ask"` when unbound/missing, `"plan"` when untrusted); detects deleted/missing workspaces (`{name} (missing)` amber pill + dismissible **Open Folder…** / `$HOME`-safe **Recreate Folder** / **Detach Workspace** banner, no ghost composer chip, regular-file guard before `showTextDocument`); subscribes to global `WS /ws/events` plus focus/visibility/dropdown refreshes with graceful `404` pruning; and propagates `vscode.workspace.isTrusted` and `onDidGrantWorkspaceTrust` live into `workspace_trusted` across `POST/PATCH /sessions`, WebSocket turns, and `GET /skills?workspace_path=...&workspace_trusted=...` (activating `AGENTS.md` and `.assistant-agent/skills/` without reloading the window). `bin/assistant-ide` rejects nonexistent explicit positional paths with clear stderr and exit `1`.
   - **Local IPC Clients (`runtime/ipc/assistant-agent.sock`):** Same-UID Unix domain socket (`0700` dir, `0600` socket, `SO_PEERCRED` auth, `lifespan="off"`) ready for upcoming IDE and external client integrations.
   - **KDE Plasma 6 Clients (`clients/`):** `assistant-agent-krunner.service` (`org.assistantagent.KRunner`, `Alt+Space` -> `ai <prompt>`) and `assistant-agent-tray.service` (`org.assistantagent.Tray`, StatusNotifierItem + interactive Polkit/Tier 1 desktop notifications).

---

## 3. Unified Browser & `@web_llm` Architecture

Browser automation and Web-LLM access share a single local browser stack (`daemon/src/assistant_agent/browser/` and `daemon/src/assistant_agent/web_llm/`) without Playwright or separate Chromium downloads.

### Engine, Client & `BrowserSubagent`

- **Binary & Chrome:** `AgentBrowserClient` (`browser/client.py`) wraps the local Rust `agent-browser` CLI (`runtime/tools/agent-browser`) driving Fedora's system Google Chrome (`/usr/bin/google-chrome-stable` via `resolve_chrome_executable`).
- **Daemon Browser Tools (`BROWSER_TOOL_SCHEMAS`):** `BrowserService` (`browser/service.py`) exposes 8 tools to the orchestrator: `browser.run_task`, `browser.open`, `browser.snapshot`, `browser.read`, `browser.inspect`, `browser.screenshot`, `browser.close` (Tier 0), and `browser.act` (Tier 1 approval-gated interactive action).
- **Isolated `BrowserSubagent` (`browser/subagent.py`):**
  - Reuses the warm local model on `127.0.0.1:8080` (`default_profile`, avoiding extra model loads).
  - Uses SPA-friendly `wait_until="domcontentloaded"` navigation, `--observe` action deltas, and a sliding snapshot window (`DEFAULT_SNAPSHOT_WINDOW = 2`) to keep context bounded.
  - **25-Step Soft Checkpoint (`step_checkpoint = 25`):** Pauses in `checkpoint_reached` so the user can inspect progress and choose **Continue (+15 Steps)** (`POST /browser/runs/{run_id}/continue`, extending by `DEFAULT_CHECKPOINT_EXTENSION = 15`) or **Stop & Take Over** (`POST /browser/runs/{run_id}/takeover`).
  - **4-Identical-Failure Loop Breaker (`max_identical_failures = 4`):** Halts repeated failing actions cleanly (`loop_breaker_triggered`).
  - **Vision-on-Demand:** `browser_visual_inspect` captures an annotated screenshot and delegates visual analysis to `VisionInspector` for canvas, charts, layout issues, or visual CAPTCHAs.

### Domain Governance, Profile Modes & Guardrails

- **Atomic Policy Store (`browser/policy.py`):** Persisted with `0600` atomic writes to `runtime/browser_policy.json`, pre-seeded with `allowlist: ["localhost", "127.0.0.1", "chatgpt.com", "gemini.google.com"]`, empty `blocklist`, `headless: false`, `profile_mode: "isolated"`, and `idle_close_seconds: 300`.
- **Navigation & Redirect Enforcement:** Dangerous schemes (`file`, `javascript`, `chrome`, `chrome-extension`, `data`, `vbscript`, `blob`, `view-source`, `filesystem`, `about`) and non-public-IP SSRF targets fail closed. Both initial navigation and HTTP/JS redirects are checked against blocklist/allowlist rules.
- **3-Choice Unknown-Domain Approvals:** Navigating to an unknown domain pauses the run for a `browser_domain` approval (`ApprovalDeck.tsx`) with three decisions:
  - `allow_once`: allows the domain for the current session only.
  - `always_allow`: persists the domain to `runtime/browser_policy.json` `allowlist`.
  - `block`: persists the domain to `blocklist` and aborts navigation.
- **Visit History & Action Guardrails:** Every visited domain is logged in SQLite `browser_domain_history`. Configurable `ActionGuardrails` (`confirm_uploads`, `confirm_downloads`, `confirm_auth_or_checkout_submits`, all `true` by default) require Tier 1 user confirmation even on allowlisted domains.
- **Profile & Visibility Modes:** Supports **Isolated Agent Profile** (`runtime/browser-profiles/browser_agent/`, with `BrowserProfileManager` also inspecting legacy `runtime/browser-profile/` if present) or **Attach to My Chrome** (`--auto-connect` via `chrome://inspect/#remote-debugging`), plus a **Headless / Visible** toggle.

### Unified `@web_llm` & Dedicated **Browser** View

- **Unified `@web_llm` Driver (`web_llm/driver.py`, `web_llm/registry.py`):**
  - Runs over `AgentBrowserClient` (`--session web_llm`, isolated `runtime/browser-profiles/web_llm/`, `0600` config at `runtime/credentials/web_llm.json`) and `BrowserSubagent` (`fast` Qwen 3.5 4B profile) with KaTeX-aware reply extraction.
  - Supports `gemini` (`https://gemini.google.com/app`) and `chatgpt` (`https://chatgpt.com`), enforces mandatory exact-secret DLP + optional `redact_pii` before submitting prompts, and performs automatic `chatgpt` <-> `gemini` sibling failover on transient errors or human-login blocks.
  - When login or CAPTCHA verification is needed, the tab stays open (`needs_human_login`) and surfaces `WebLlmLoginAlertBanner` (**Bring Window to Front** + **Resume / Mark Ready**).
  - Acts as a Tier 3 cloud fallback in `CloudRouter.consult()` or can be prioritized explicitly via `@web_llm`, `@web_llm:gemini`, or `@web_llm:chatgpt` (including Smart Hybrid orchestrator routing for prompt-only workers).
- **Dedicated Browser Sidebar View (`web/src/components/BrowserView.tsx` & `WebLlmSection.tsx`):**
  - **Engine & Session Control:** Binary/Chrome readiness pills, Headless & Profile Mode selectors, **Run Browser Doctor** (`POST /browser/doctor` verifying binary, Chrome, live loopback snapshot, and `0` stray PIDs), and **Close Chrome**.
  - **Domain Allowlist, Blocklist & Visit History:** Add/remove domains and clear visit history.
  - **Agent Loop & Action Guardrails:** Tune `step_checkpoint`, `max_identical_failures`, `idle_close_seconds`, and upload/download/auth-checkout confirmation toggles.
  - **Web-LLM Browser Fallback (Tier 3):** Relocated here from `APIs`, providing master enablement, default provider (`gemini` / `chatgpt`), idle auto-close, PII redaction, per-site health status, and 1-click **Open Sign-In Window**, **Test Web-LLM**, **Bring Window to Front**, and **Close Chrome** controls.

### Key Daemon Route Groups (`daemon/src/assistant_agent/api/`)

- **Modular Router Layout:** `api/app.py` (`831` lines) is a pure composition root owning `AppState`, `create_app()`, lifespan, auth/security and colliding-route content-negotiation middleware, `GET /health`, `ApiContext` wiring, `GET /favicon.ico`, `/assets`, `GET /`, and the `GET /{full_path:path}` SPA fallback route. Shared dependencies live in `api/context.py` (`ApiContext`), and all 8 domain routers (`177` total routes) register via `app.include_router(...)` before the SPA fallback route:
  - `api/routers/models.py`: `/models`, `/cloud/*`, `/web-llm/*`, `/orchestrator/*`
  - `api/routers/connectors.py`: `/connectors`, `/mcps/*`, `/browser/*`
  - `api/routers/coding.py`: `/coding/*`
  - `api/routers/sessions.py`: `/sessions*`, `/runs/active`, `/uploads/image*`, `/workspace/*`
  - `api/routers/approvals.py`: `/approvals*`, `/audit`, `/activity*`, `/security/*`
  - `api/routers/settings.py`: `/settings/prompts*` (incl. `GET /settings/prompts/preview`), `/profile*`, `/system/tools`, `/memories*`, `/skills*`, `/data/*`, `/vision/inspect`, `/ops/*`
  - `api/routers/telegram.py`: `/telegram/status`, `/telegram/config`, `/telegram/token`, `/telegram/start`, `/telegram/stop`, `/telegram/test-ping` (all bearer-auth protected; raw `bot_token` never returned)
  - `api/routers/ws.py`: `WS /ws/events` (global cross-client lifecycle stream with `ping`/`pong`) and `WS /ws/sessions/{session_id}` (backed by `EventBus`)

- `/browser/*`: `GET /status`, `PATCH /settings`, `GET /policy`, `POST|DELETE /policy/allowlist`, `POST|DELETE /policy/blocklist`, `DELETE /history`, `DELETE /history/{domain}`, `POST /close`, `POST /doctor`, `POST /runs/{run_id}/continue`, `POST /runs/{run_id}/takeover`.
- `/web-llm/*`: `GET /status`, `PATCH /settings`, `POST /open-signin`, `POST /focus`, `POST /close-browser`, `POST /test`, `POST /providers/{site}/resume`.
- `/coding/*`: `GET|PATCH /policy`, `PATCH /policy/protected`, `GET|DELETE /history`, `GET /changes`, `POST /changes/accept-all`, `POST /changes/revert-all`, `POST /changes/{change_id}/accept`, `POST /changes/{change_id}/revert`, `GET /checkpoints`, `POST /checkpoints/{turn_id}/restore`, `POST /generate-commit-message`, `GET /doctor`, `POST /cache/clear`.
- `/orchestrator/*`: `GET|PATCH /settings`.
- WebSocket events (`WS /ws/events` and `WS /ws/sessions/{session_id}`): backed by `EventBus` (`api/event_bus.py`), delivering monotonic `event_id` envelopes with zero duplicates across global (`session_created`, `session_updated`, `session_deleted`, `approval_required`, `approval_resolved`, `coding_pending_changes_updated`, `checkpoint_created`, `checkpoint_restored`, `orchestrator_settings_updated`) and active-session live streaming events (`reasoning_chunk`, `reasoning_done`, `content_chunk`, `tool_call_started`, `tool_call_finished`, `assistant_message`, plus subagent/browser events).
- **True End-to-End SSE Streaming & Cloud Thinking (`llm/client.py`, `cloud/adapters.py`, `cloud/router.py`, `agent/orchestrator.py`):** `LocalLLMClient`, `OpenAICompatibleAdapter`, and `AnthropicMessagesAdapter` stream with `stream: true` and cancel cleanly on `asyncio.CancelledError`, parsing `reasoning_content`, `reasoning`, `reasoning_details`, inline/unclosed `<think>` blocks, Anthropic `thinking_delta`/`text_delta`/`input_json_delta`, and index-keyed parallel `tool_calls`. Intra-turn `reasoning_content` is preserved on assistant tool-calling messages in multi-step loops. `resolve_cloud_thinking_config` exposes provider/model-aware `thinking_mode` (`"effort"` / `"toggle"` / `"none"`) on `GET /models` and omits unsupported params on non-reasoning models. Newly discovered unprobed cloud catalog models default to `"unverified"` (promoted to `"healthy"` on first live success; `404` deprecations report explicit `"deprecated (upstream 404)"` errors).
- SPA fallback routing: `GET /` serves token-injected `web/dist/index.html` with `Cache-Control: no-store`; unmatched client-side `GET` routes (`/chat`, `/chat/{session_id}`, `/settings`, `/settings/{section}`, etc.) serve `index.html` with `Cache-Control: no-store, no-cache`. Missing `/assets/*`, `/api/*`, `/ws/*`, and static file-extension paths return `404`, and non-`GET` requests never return `index.html`. Browser HTML navigations (`Accept: text/html`, no `Authorization`, no query params) to colliding API paths (`/activity`, `/settings/prompts`) are content-negotiated to `index.html` while preserving JSON/`401` API behavior.
- Other core route groups: `/health`, `/models`, `/sessions/*`, `/runs/active`, `/approvals/*`, `/activity*`, `/mcps/*` (`/custom`, `/google/*`, `/github/*`), `/cloud/*`, `/profile/*` (including `/browser-profiles*`), `/skills/*`, `/data/*`, `/workspace/*`, `/ops/*`, `/security/*`, `/settings/*`, `/system/tools`, `/connectors`, `/memories*`, `/vision/inspect`.

---

## 4. Rust + Python Hybrid Coding Engine, Orchestrator & Local IPC

### Rust Workspace (`crates/Cargo.toml`)

- **`crates/assistant-policy`:** Deterministic shared policy library covering schema (`types.rs`), symlink-resolved allowlist/protected-path enforcement (`path_policy.rs`), and shell AST command validation (`command_policy.rs`).
- **`crates/assistant-code` (`./bin/assistant-code` -> `crates/target/release/assistant-code`):**
  - Runs coding commands inside rootless Fedora `bubblewrap 0.13.1` (`sandbox.rs`): `--die-with-parent`, `--new-session`, `--unshare-user` before `--disable-userns`, offline `--unshare-net` by default (`sandbox_network_enabled: false`) with optional per-invocation `allow_network: bool` on `code_run` (omits `--unshare-net` strictly for that call without mutating `coding_policy.json`, defense-in-depth `requires_approval` when global network is disabled), non-interactive env defaults (`CI=true`, `NPM_CONFIG_YES=true`, `GIT_TERMINAL_PROMPT=0`), offline-only fast-fail retry caps (`NPM_CONFIG_FETCH_RETRIES=0`, `NPM_CONFIG_FETCH_RETRY_MINTIMEOUT=500`, `NPM_CONFIG_FETCH_RETRY_MAXTIMEOUT=1000`, `PIP_RETRIES=0`, `PIP_DEFAULT_TIMEOUT=5` injected strictly when `!network_enabled`), package-manager cache redirection into `runtime/sandbox-cache/` (`0700`), read-only `.git/hooks` overlay when `block_git_hooks_write` is enabled, host secret env var stripping (`KEY`, `SECRET`, `TOKEN`, `PASSWORD`, `CREDENTIAL`), and a self-correcting `hint` field when offline DNS/network signatures (`EAI_AGAIN`, `ENOTFOUND`, `EAI_NONAME`, `ERR_SOCKET_TIMEOUT`, `ETIMEDOUT`, etc.) or network-tool timeouts occur while network is disabled.
  - Enforces process-group isolation and cleanup on `code_run` (`sandbox.rs`): spawns with `CommandExt::process_group(0)` alongside `--die-with-parent`, wraps child execution in an RAII `ChildGroupGuard`, verifies both parent reap and `kill(-pgid, 0) == ESRCH` across `SIGTERM` (`250ms`) → `SIGKILL` (`250ms`) on timeout/drop, and reports `timed_out: true` (omitted on normal runs).
  - Applies a quote-aware foreground dev-server guardrail (`detect_foreground_dev_server`) in `code_run` (`mcp.rs`): hard `Block` denials still execute first; non-blocked foreground dev/watch servers (`npm`/`pnpm`/`yarn` dev/start, `next dev`, bare `vite`/`dev`/`serve`/`preview`, `uvicorn`, `flask run`, `manage.py runserver`, `cargo watch`) fail immediately (`exit_code: 2`, `duration_ms: 0`) before command/network approval or `bwrap` spawn with a redirect hint to `coding__code_bg_start` / `coding__code_bg_stop`.
  - Exposes 10 stdio MCP tools (`mcp.rs`) with ordered wire `tools/list` schemas (`OrderedProperties`/`ToolInputSchema`/`handle_message_json()` emitting `path`/`command`/`pattern`/`proc_id` first, `"additionalProperties": false`, property descriptions, preconditions, and `When NOT to Use` boundaries): `code_mkdir`, `code_read`, `code_edit`, `code_write`, `code_glob`, `code_grep`, `code_run`, `code_bg_start`, `code_bg_logs`, `code_bg_stop`.

### Daemon Coding Control Plane (`daemon/src/assistant_agent/coding/`)

- **`CodingPolicyStore` (`policy_store.py`):** Atomic `0600` policy at `runtime/coding_policy.json` (`allowed_directories`, `protected_directories`, `block_git_hooks_write`, `allowed_commands`, `blocked_commands`, `sandbox_enabled`, `sandbox_network_enabled`, `default_coding_mode: "plan" | "ask" | "code"`, `default_permission_mode: "request_review" | "auto" | "turbo"`, `default_auto_apply_edits`). Legacy global keys (`zed_window_mode`, `active_workspace`) are safely ignored on load/update and omitted on atomic save. Modifying `protected_directories` or disabling `block_git_hooks_write` requires `PATCH /coding/policy/protected` with explicit override confirmation.
- **Per-Session Workspace Scoping & Recursive Folder Permissions:** SQLite `sessions` stores nullable `workspace_path` (`NULL` by default on Web UI & Telegram; pinned by IDE, `/workspace`, or folder attach), `permission_mode` (`"request_review" | "auto" | "turbo"`, default `"request_review"`), and `auto_apply_edits` (default `0`/`false`). `SessionResponse` / `SessionDetailResponse` expose computed `workspace_exists: bool | None` (`True` existing dir, `False` missing/non-dir, `None` unbound), and `_check_missing_session_workspace` in `orchestrator.py` fails fast (`ok: False`, `code: "workspace_missing"`) at the top of both `_evaluate_coding_gate` and `_execute_coding_tool_tracked` before any `coding.*` dispatch or `bwrap` spawn. Canonical symlink-safe helpers `is_path_within_protected_dirs`, `is_path_within_allowed_dirs`, and `validate_workspace_path` grant recursive subfolder scope under approved folders while running the immutable Protected Blocklist (`~/.ssh`, `~/.gnupg`, `~/.aws`, `~/.config`, `~/.kube`, `~/.pki`, `~/.local/share/keyrings`, `~/.password-store`, `/etc`, `/root`, `/proc`, `/sys`, `/dev`, `runtime/credentials/`) **first** and failing closed on symlink escapes. Effective workspace priority: explicit session `workspace_path` -> target path validated against recursive `allowed_directories` (no legacy global `active_workspace` fallback).
- **Coding Modes, Permission Modes, `turbo` & One-Shot Network Hard Ceilings:** Three coding modes (**Plan** read-only, **Ask** approve writes/commands, **Code** auto-write inside workspace) combine with three permission modes: `request_review` (default; prompts before edits/sensitive commands while preserving `coding_mode="code"` inside workspace), `auto` (allows nested edits and safe/test commands inside approved folders when `coding_mode == "code"`; prompts on destructive commands or external writes), and `turbo` (auto-approves inside approved folder scope without interactive prompts when `coding_mode == "code"` — directly applying writes with Turn Checkpoints even when `auto_apply_edits=false`, without mutating SQLite `auto_apply_edits` — **while unconditionally enforcing `bwrap` sandbox isolation (`_require_sandbox=True`), the immutable Protected Blocklist, `.git/hooks`, `plan`/`ask` write ceilings, outside-workspace approval, `sudo` deny, Tier 2 `pkexec`, Tier 3 Send PIN, and Tier 4 forbidden**). For daemon-approved `coding.*` calls, `_execute_coding_tool_tracked` bridges session-scoped workspaces to `assistant-code` via `_approved_once=True` (never set on `coding.code_run(allow_network=True)` while `sandbox_network_enabled=false`; Rust `PathVerdict::Blocked`/`CommandDecision::Block` remain enforced). Whenever global `sandbox_network_enabled` is `false` and `coding.code_run` requests `allow_network: true`, the daemon enforces a hard `tier_1_network` / `coding_network` ceiling across `request_review`, `auto`, AND `turbo` modes (even for allowlisted commands), presenting a 2-choice `Allow Once` / `Deny` card (`choices: ["allow_once", "deny_once"]`); `_resolve_coding_approval` coerces any `always_allow`/`block` submission to `allow_once`/`deny_once` so `runtime/coding_policy.json` is never mutated. Standard coding approval cards offer 4 choices (`allow_once`, `always_allow`, `deny_once`, `block`), displaying command/path details, `Sandboxed (bwrap)` badge, and suggested pattern.
- **Seamless Coding Approval Auto-Resume (`orchestrator.py`, `api/routers/approvals.py`):** Coding `approval_payload` captures `model_profile`, `reasoning_effort`, and `parent_turn_user_message_id`. On `allow_once`/`always_allow`, `_resolve_coding_approval` executes the approved tool, persists the tool result in SQLite before emitting `approval_resolved`/`tool_call_finished`/`turn_started`, updates `read_files_in_session` (e.g., after `code_write`), and automatically resumes `_run_turn_loop` preserving exact model (zero silent fallback), effort, mode, active toolsets, skills/workspace context, and `read_files_in_session` (skipping premature resume if other pending approvals remain in the session). `POST /approvals/{approval_id}/resolve` executes non-PIN pending resolutions through `RunManager` + `EventBus` so resumed turns and chained `approval_required` pauses stream live to Web UI and VSCodium IDE without leaking active-run locks; `deny_once`/`block` remain strictly terminal.
- **Safe Local `[REDACTED_USER]` & `~` Un-Redaction (`policy/engine.py`):** Before canonicalization, allowlist checks, Protected Blocklist checks, Read-Before-Edit checks, and local MCP dispatch (`coding`, `files_rag`, `dev_ops`, `fedora_sys`, `vision`), `unredact_local_path` / `normalize_local_tool_path_args` expand `[REDACTED_USER]` and `~/` to the local host path and resolve relative paths against `session.workspace_path` while preserving lexical paths (no premature symlink dereference) so the Protected Blocklist inspects both lexical and symlink-resolved targets. Outbound cloud DLP scrubbing (`cloud/privacy.py`) remains completely unchanged, keeping `[REDACTED_USER]` scrubbed on outbound cloud requests.
- **Conflict-Safe Ephemeral Pending Diffs (`staging.py`) & Hash-Verified Turn Checkpoints (`checkpoints.py`):** When `auto_apply_edits=false` (default, and `permission_mode != "turbo"`), pre-edit backups and manifests live strictly on disk under `runtime/staging/<run_id>/` (`0700`) and are deleted on accept/revert; reverts verify `sha256_after` and return HTTP `409` (`conflict: true`) on external edits. When `auto_apply_edits=true` or `permission_mode == "turbo"`, `CheckpointStore` snapshots original pre-turn bytes on first write under `runtime/checkpoints/<session_id>/<turn_id>/` (`0700` dirs / `0600` files), records `post_sha256` after writes, caps retention at 20 turns per session (protected in `scripts/maintain_runtime.py`), and emits `checkpoint_created` / `checkpoint_restored`. `POST /coding/checkpoints/{turn_id}/restore` re-hashes files on disk, returns HTTP `409 Conflict` (`detail: { message, drifted_files }`) on drift when `force=false`, and re-checks the Protected Blocklist before every write/unlink.
- **Commit Message Generation (`POST /coding/generate-commit-message`):** Resolves repo path (`repo_path` -> session `workspace_path`), validates against the Protected Blocklist and `git rev-parse --show-toplevel`, collects staged diff excluding lockfiles/minified assets (bounded to 16 KB) and last 10 commit subjects (gracefully empty on unborn repos), strips markdown fences/quotes, and enforces strict fail-closed model resolution (zero silent fallback).
- **SQLite History & Diagnostics (`history.py`, `doctor.py`):** Records coding commands in SQLite `coding_command_history` (`command`, `cwd`, `exit_code`, `duration_ms`, `decision`, `sandboxed`, `created_at`). `CodingDoctor` checks `bwrap`, `rustc`, `cargo`, `assistant_code`, `ipc_socket` (`runtime/ipc/assistant-agent.sock` `0600` + connectable), `inotify_max_user_watches`, `runtime/ipc` (`0700`), `runtime/sandbox-cache` (`0700`), and `coding_mcp`.

### Orchestrator Modes & Custom Sub-Agent Model Pool

- **`OrchestratorPolicyStore` (`orchestrator_policy.py`):** Atomic `0600` config at `runtime/orchestrator_policy.json` (`default_execution_mode: "individual" | "orchestrator"`, `custom_subagent_models_enabled`, `subagent_model_pool`).
- **Execution Modes:** Both **Individual** and **Orchestrator** modes expose the Main Model selector (local `llama-swap`, configured Cloud API models, and `@web_llm`). When `custom_subagent_models_enabled` is `false`, sub-agent selection uses **Smart Auto**; when `true`, the orchestrator selects dynamically strictly from `subagent_model_pool` (configured in the **`Workspace`** view).

### Generic Dual-Listener Unix Socket & Kernel `SO_PEERCRED` Auth

- **Daemon Dual-Listener (`daemon/src/assistant_agent/api/uds_auth.py`, `main.py`):** Runs the same FastAPI app on primary TCP `127.0.0.1:8787` (normal lifespan + bearer-token auth) and secondary Unix domain socket `runtime/ipc/assistant-agent.sock` (`0700` dir, `0600` socket, `ASSISTANT_IPC_SOCK` env override, `lifespan="off"` so startup/MCP spawning never execute twice). Both HTTP (`H11Protocol`) and WebSocket (`WebSocketsSansIOProtocol`) UDS protocols verify Linux `SO_PEERCRED` `(pid, uid, gid)` in `connection_made`, immediately dropping mismatched-UID peers before parsing bytes and tagging verified ASGI `scope["uds_peer_uid"]` strictly server-side.
- **Generic `client_source` Sync:** SQLite `sessions.client_source` supports `"web"` (default), `"ide"`, and `"telegram"`, normalizing any legacy `"zed"` rows to `"ide"` on read. `session_created` / `session_updated` WebSocket broadcasts update the Web UI sidebar live with generic **`IDE`** / **`Telegram`** badges.
- **Telegram Outbound Long-Polling Bridge (`daemon/src/assistant_agent/telegram/`):**
  - **Zero Inbound Ports:** Uses `python-telegram-bot` v22 non-blocking async long-polling (`initialize()`, `start()`, `updater.start_polling(drop_pending_updates=True)`, `updater.stop()`, `stop()`, `shutdown()`) integrated cleanly with FastAPI lifespan; daemon remains strictly loopback-bound (`127.0.0.1:8787` + `runtime/ipc/assistant-agent.sock`).
  - **Secure `0600` Store & DLP (`telegram/store.py`):** Persists config and `chat_session_map` atomically (`atomic_write_json(..., dir_mode=0o700, file_mode=0o600)`) at `runtime/credentials/telegram.json` without creating the file when unconfigured, registers/unregisters `bot_token` with the exact-secret DLP registry (`memory/dlp.py`), returns only masked `token_hint`, and enforces fail-closed validation (positive deduplicated `allowed_user_ids` + non-empty `bot_token` required before enabling/starting).
  - **Whitelist, Two-Way Sessions & Inline Approvals (`telegram/service.py`):** Silently drops unauthorized numeric `effective_user.id` values on every message, command, and callback query; runs authorized chats through `RunManager`/`AgentOrchestrator` with `client_source="telegram"`, exact `last_model_id` / `last_model_available` enforcement (no silent fallback), 4,096-char code-fence-aware chunking, and commands (`/start`, `/help`, `/new`, `/sessions`, `/resume`, `/model`, `/mode`, `/workspace`, `/stop`). Subscribes to `EventBus` global events (`approval_required`, `approval_resolved`) to push compact `<= 64`-byte callback buttons (4-choice coding, 3-choice browser domain, 2-choice standard Tier 1) and clear stale buttons when resolved from Web UI/IDE.
  - **Tier 2 & Tier 3 Desktop-Only Guardrails:** `tier_2_privileged` (`pkexec`) and `tier_3_external_send` / `requires_send_pin` approvals NEVER attach Telegram approve buttons and any direct remote callback attempting to resolve them is refused with a desktop-only alert (`Polkit` / local Web UI Send PIN).
- **Retired Zed/ACP Integration:** Isolated Zed (`./bin/zed`, `config/zed/`, `infra/zed/`, `docs/zed/`, `runtime/zed-data/`) and the Rust ACP bridge (`crates/assistant-acp/`, `./bin/assistant-acp`, `runtime/acp/`) were retired in Task 15A.1.

### Runtime Directory Map (`0700` Isolated Dirs)

| Path | Mode | Purpose |
| --- | --- | --- |
| `runtime/credentials/` | `0700` / files `0600` | Sacred vaults & OAuth tokens (cloud providers, Google, GitHub, Web-LLM) |
| `runtime/ipc/` | `0700` | Generic local IPC directory containing `assistant-agent.sock` (`0600`) |
| `runtime/sandbox-cache/` | `0700` | Package-manager caches redirected from sandboxed coding commands |
| `runtime/staging/` | `0700` | Ephemeral pre-edit backups and manifests for pending diffs |
| `runtime/checkpoints/` | `0700` | Hash-verified per-turn file checkpoints for `auto_apply_edits` (max 20 turns/session) |
| `runtime/coding_policy.json` | `0600` | Atomic coding workspace, sandbox, path, and command policy |
| `runtime/orchestrator_policy.json` | `0600` | Atomic default execution mode and custom sub-agent model pool |

---

## 5. Deterministic Policy Gatekeeper (Tiers 0–4)

Every tool call passes through deterministic rules in `daemon/src/assistant_agent/policy/engine.py` before execution; the LLM never self-polices. Every request, tier, approval decision, and outcome is logged in SQLite.

| Tier (`PolicyTier`) | Mechanism | Behavior & Examples |
| --- | --- | --- |
| **Tier 0 (`tier_0_read_only`)** | `AUTO_ALLOW` | Auto-runs read-only & bounded tools (`fedora_sys` queries, `git_status`, `web_search`, common-folder reads, `browser.open`/`snapshot`/`read`/`run_task`, `kde_wayland.audio_status`, `vision.inspect_image` on safe paths, `memory.*`, `skills.*`, `data.*`, `tools.activate`, `subagent.delegate`, `cloud.consult`/`status`, read-only `google.*`/`github.*`). |
| **Tier 1 (`tier_1_local_write`)** | `REQUIRE_APPROVAL` | Produces a dry-run preview/diff or action preview and pauses for explicit user approval (`git_commit`, `systemd_user_action`, `files_rag` CoW writes & elevated reads, `kde_wayland` clipboard/screenshot/audio/power writes, `browser.act`, `google.gmail_create_draft`, custom MCP default, unknown-domain & guardrail confirmations). |
| **Tier 2 (`tier_2_privileged`)** | `REQUIRE_APPROVAL_AND_PKEXEC` | Requires explicit user approval AND executes via `pkexec` (native KDE Polkit prompt) for `fedora_sys.systemd_system_action` and `fedora_sys.dnf_install_upgrade`. Never uses `sudo` or cached credentials. |
| **Tier 3 (`tier_3_external_send`)** | `REQUIRE_APPROVAL` + External Auth | Gated by external-send kill switch, optional `scrypt` Send PIN, and SHA-256 payload binding (`google.gmail_send`, `google.calendar_create_event`, `github.create_pr`, `github.merge_pr`, wildcard `*.send_*` / `*.publish_*`). |
| **Tier 4 (`tier_4_forbidden`)** | Fail-closed `DENY` | Blocks unregistered tools, `sudo`, `setenforce`, `rm -rf /`, X11 tools (`xdotool`, `xclip`, `xsel`), `0.0.0.0`, private-IP SSRF, `/etc/shadow`, and any reference to `runtime/credentials/`, `daemon.token`, or registered runtime secrets. |

---

## 6. Cloud Gateway & `@` Connectors

- **Explicit Cloud Gateway (`daemon/src/assistant_agent/cloud/`):** User-configured providers and multi-key pools stored in `0600` `runtime/credentials/cloud_providers.json` (8 presets including `nvidia_nim`, `openrouter`, `gemini`, `openai`, `groq`, `deepseek`, `anthropic`, `custom`). Uses `OpenAICompatibleAdapter` and `AnthropicMessagesAdapter` (`anthropic-version: 2026-10-21`), headroom-first load spreading, 3-layer catalog enrichment (`models.dev` + NGC + provider APIs), 24h Bayesian penalty-only reliability scoring, Paid Pool USD/token caps, and mandatory exact-secret DLP + optional `redact_pii`.
- **Connectors & Slash Commands (`daemon/src/assistant_agent/connectors/registry.py`):**
  - `@` mentions: `@fedora_sys`, `@dev_ops`, `@web_search`, `@files_rag`, `@kde_wayland`, `@google`, `@github` (when connected), `@browser`, `@data`, `@memory`, `@web`, `@file:<path>`, `@git`, `@screen`, and `@web_llm[:gemini|:chatgpt]`.
  - `/` commands: `/compact [focus]` and `/browser <task>`.

---

## 7. Security & Operational Invariants

- **Local-First, Zero Silent Cloud Fallbacks:** Default inference runs locally on `127.0.0.1:8080`; if unreachable, the daemon fails loudly. Cloud APIs and `@web_llm` run only when explicitly configured or selected by the user.
- **Loopback Binding & Auth:** Inference (`127.0.0.1:8080`), daemon (`127.0.0.1:8787`), and SearXNG (`127.0.0.1:8888`) bind strictly to loopback. Protected routes enforce `Authorization: Bearer <token>` from `0600` `runtime/daemon.token`, `Host`/`Origin` DNS-rebinding checks (`403`), and `nosniff` / `DENY` / `no-referrer` headers.
- **Wayland, PipeWire & SELinux Native:** Zero X11 tooling; uses KDE D-Bus, KRunner, `wl-clipboard`, `spectacle`, PipeWire, and SELinux `:Z` labels on rootless Podman volumes.
- **Credentials & State Integrity:** `runtime/credentials/` files retain `0600` permissions (`0700` dir) and are registered in the in-memory exact-secret DLP scrubber (`memory/dlp.py`). Persistent JSON vaults/policies write atomically (`mkstemp` + `fsync` + `os.replace`). File tools enforce allowlists and `Path.resolve()`.
- **Memory & Hygiene:** Subagents and `BrowserSubagent` reuse the warm local model or cloud pools without extra local model swaps, `llama-swap` / `agent-browser` auto-unload on idle, and `llama.cpp/`, `models/`, `bin/`, and `runtime/` remain strictly gitignored.
