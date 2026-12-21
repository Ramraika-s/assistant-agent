# Audit Ledger — Task 17A (Live Multi-Layer Full-Stack Audit)

**Date:** `2026-12-21`
**Mode:** Strictly read-only investigation, reproduction, and root-cause diagnosis (**zero** application source code modified; **zero** credential files modified).
**Host & Runtime:** Fedora Linux (`x86_64`), Google Chrome `157.0.8103.78`, `agent-browser 0.45.1`, VSCodium `1.143.17232` (`c072cf642cbbadabefa22f39c58cc902a8b7427f`), Daemon `assistant-agent-daemon.service` (`127.0.0.1:8787` + `runtime/ipc/assistant-agent.sock`), `llama-swap` (`127.0.0.1:8080`).
**Live Evidence Archive (gitignored):** `runtime/test-artifacts/audit-17a/`

---

## 1. Executive Summary

### Live `llama-swap` / `llama-server` Flags Verified
- **`fast` (Qwen 3.5 4B — tested live):**
  `./bin/llama-server --model models/Qwen3.5-4B-Uncensored-HauhauCS-Aggressive-Q8_0.gguf --mmproj models/mmproj-Qwen3.5-4B-Uncensored-HauhauCS-Aggressive-BF16.gguf --host 127.0.0.1 --port 5801 -ngl 99 -t 8 -fa on -ctk bf16 -ctv bf16 -c 32768 --jinja --reasoning auto --reasoning-format deepseek --temp 0.7 --top-p 0.8 --top-k 20 --min-p 0.0 --repeat-penalty 1.0 --presence-penalty 1.5`
- **`primary` (GPT-OSS 20B — config verified in `infra/llama-swap/config.yaml:8-26`):** `-c 32768 --jinja` (**no** `--reasoning` flag).
- **`vision` (Qwen 3.5 9B — config verified in `infra/llama-swap/config.yaml:54-78`):** `-c 65536 --jinja --reasoning auto --reasoning-format deepseek`.

### Real Models Tested (No Mocks)
| Model ID | Pool | Tools / Reasoning | Live Outcome |
|---|---|---|---|
| `fast` (`Qwen 3.5 (4B)`) | Local GPU (`llama-swap`) | `tools=true`, `thinking_mode=toggle` (`off`/`on`) | **PARTIAL** — Completes chat & `fedora_sys.get_current_time`, **zero** `content_chunk` streaming; `enable_thinking=true` with `max_tokens=512` exhausted all 492/512 tokens in `reasoning_content` (`finish_reason: "length"`, empty content, `116.3s`); `reasoning_effort="medium"` silently fell back to `off`. |
| `cloud:nvidia_nim:nemotron-3-nano-omni-30b-a3b-reasoning` | Cloud Free (`nvidia_nim`) | `tools=true`, `supports_reasoning=true`, `thinking_mode=none` | **PARTIAL** — Fast & reliable (`1.85s` chat, `6.10s` tool call, passed `@google` & `@github` probes), **zero** `content_chunk` streaming; no thinking control exposed. |
| `cloud:nvidia_nim:glm-5.3-flash` | Cloud Free (`nvidia_nim`) | `tools=true`, `supports_reasoning=true`, `thinking_mode=none` | **FAIL** — Timed out >`120s` during Probe 4 `@google` run; circuit breaker placed it in `cooling_down (retry in 103s)`. |
| `cloud:nvidia_nim:nemotron-3.5-decision-8b` | Cloud Free (`nvidia_nim`) | `tools=true`, `supports_reasoning=false`, `thinking_mode=none` | **FAIL** — Listed `healthy` in `GET /models`, returned HTTP `404: 404 page not found`; auto-deprecated by `cloud/router.py:802-804` and disappeared from `GET /models`. |

### Pass / Fail Matrix
| Layer | Check | Status | Notes |
|---|---|---|---|
| **Daemon** | `GET /health`, UDS `SO_PEERCRED`, 9 MCP servers | **PASS** | `127.0.0.1:8787` + `runtime/ipc/assistant-agent.sock` (`0600`). |
| **Daemon** | True SSE token/thinking streaming | **FIXED in 17B** | Live verified: `fast` emitted `147` `reasoning_chunk` + `61` `content_chunk`; `nemotron-3-nano` emitted `1345` `reasoning_chunk` + `34` `content_chunk` (`BUG-02`). |
| **Daemon** | Cloud thinking controls & `reasoning_details` | **FIXED in 17B** | All `13` reasoning-capable cloud models expose `thinking_mode="toggle"`/`"effort"` in `GET /models` (`BUG-08` daemon). |
| **Daemon** | `POST /sessions/{id}/chat` compatibility w/ IDE | **FIXED in 17D** | IDE stopped sending forbidden `coding_mode` (`BUG-01`); live verified `0` HTTP `422` on both `fast` and free cloud. |
| **Daemon** | Session `last_model_available` & `active_workspace` | **FIXED in 17B** | `last_model_id or rec.model_profile` check (`BUG-12` daemon); global `active_workspace` retired from daemon & `coding_policy.json` (`BUG-09` daemon). |
| **Web UI** | All 7 routes (`1920×1057` & `960×1057`), `0` console/page/HTTP errors | **PASS** | `0` console errors, `0` warnings, `0` page errors, `0` HTTP `>=400`, `0` root `overflowX`, `0` duplicate IDs, `0` missing `id`/`name`. |
| **Web UI** | Chat composer, message action buttons, dropdown CSS | **FIXED in 17C** | All **55 missing CSS classes** restored in `packages/agent-ui/src/styles/agent-ui.css` (`BUG-11`); vision controls tucked into `+` menu (`BUG-16`). |
| **Web UI** | Live tool-turn rendering & workspace chip | **FIXED in 17C** | Global `active_workspace` leak retired (`BUG-09` Web); duplicate `ASSISTANT TOOL STEP` + `Generating...` merged (`BUG-10`); phantom `Thinking...▸` suppressed (`BUG-17`). |
| **Web UI** | Slash commands, Local Permissions, `Ctrl+K`, Orchestrator flyout | **PASS** | All verified live via headless Chrome CDP (`command-palette-1920.png`, `chat-orchestrator-1920.png`). |
| **VSCodium IDE** | Extension dist parity (`clients/vscode-extension/dist` vs installed) | **PASS** | `diff -rq` returned identical files (`package.json` differs only in VSIX packaging formatting). |
| **VSCodium IDE** | Extension `enabledApiProposals` (`scmInputBox`) | **FIXED in 17D** | Removed obsolete `enabledApiProposals` and proposed `scm/inputBox` menu (`BUG-03`); `Generate ✨` runs via stable `scm/title` + Command Palette (zero proposed APIs). |
| **VSCodium IDE** | Extension activation on untrusted workspace | **FIXED in 17D** | Added `capabilities.untrustedWorkspaces: "limited"` (`BUG-04`); live verified activation in both `trusted=false` and `trusted=true` `exthost.log`. |
| **VSCodium IDE** | Send message & WS parity vs Web UI | **FIXED in 17D** | No `coding_mode` (`BUG-01`), reconciled `reasoningEffort` (`BUG-05`), FastAPI `422` array parsing (`BUG-06`), incremental streaming / WS / run reattach / live autocomplete (`BUG-07`), and dead `assistantAgentActivity` removed (`BUG-20`). |
| **Connector** | `@google` (5 accounts, read-only `list_accounts` + `gmail_list`) | **PASS** | `200 completed` (`3ms` + `1105ms`). Zero writes/sends. |
| **Connector** | `@github` (`@Ramraika-s`, read-only `list_accounts` + `list_repos`) | **PASS** | `200 completed` (`4ms` + `1624ms`). Zero writes/PRs. |
| **Connector** | `@browser` (Doctor + `example.com` domain guardrail + close) | **PASS** | `doctor.ok=true`; `example.com` paused with `tier_1_local_write` approval (immediately denied `deny_once`); closed cleanly. *(Minor orphan `active_run` on session delete — `BUG-19`.)* |
| **Connector** | `@web_llm` (direct model picker isolation) | **PASS** | `enabled=true`, `gemini`/`chatgpt` healthy, absent from `/system/tools` and `/connectors`. |
| **Connector** | `Telegram` (live status + single `POST /telegram/test-ping`) | **FAIL (P1)** | `state: "unconfigured"`, `has_token: true`, `allowed_user_ids: []`, `enabled: false`; `POST /telegram/test-ping` returned `200 {"ok":false,"sent_to":[],"error":"No allowed_user_ids configured in Telegram whitelist."}` (`BUG-13`). |

### Task Bug Mapping Summary (20 / 20 Bugs Resolved)
- **P0 Critical (4/4 fixed):** `BUG-01` (17D), `BUG-02` (17B), `BUG-03` (17D), `BUG-04` (17D)
- **P1 High (10/10 fixed):** `BUG-05` (17D), `BUG-06` (17D), `BUG-07` (17D), `BUG-08` (17B/17C), `BUG-09` (17B/17C/17D), `BUG-10` (17C), `BUG-11` (17C), `BUG-12` (17B/17C), `BUG-13` (17B/17C — user enables bot whitelist in UI), `BUG-14` (17B)
- **P2 Polish & Layout (6/6 fixed):** `BUG-15` (17C), `BUG-16` (17C), `BUG-17` (17C), `BUG-18` (17C), `BUG-19` (17B), `BUG-20` (17C/17D)

---

## 2. Confirmed Bugs

### P0 — Critical

#### `BUG-01` — IDE sends forbidden `coding_mode` field on `POST /sessions/{id}/chat`, causing HTTP `422` on EVERY send — **FIXED in 17D**
- **Component:** `ide` (contract mismatch with `daemon`)
- **Repro Steps:**
  1. Send `POST /sessions/{id}/chat` with the exact payload built by `AgentPanelApp.tsx:878-890` (including `"coding_mode": "ask"`).
  2. Repeat for both local (`fast`) and cloud (`cloud:nvidia_nim:glm-5.3-flash`).
- **Observed Evidence:** `runtime/test-artifacts/audit-17a/probe1-wire.json` (`ide_422_repro`):
  - `fast`: HTTP `422` — `{"detail":[{"type":"extra_forbidden","loc":["body","coding_mode"],"msg":"Extra inputs are not permitted","input":"ask"}]}`
  - `cloud:nvidia_nim:glm-5.3-flash`: HTTP `422` — `{"detail":[{"type":"extra_forbidden","loc":["body","coding_mode"],"msg":"Extra inputs are not permitted","input":"ask"}]}`
- **Root Cause:**
  - `clients/vscode-extension/webview/AgentPanelApp.tsx:885` sends `coding_mode: codingMode`.
  - `clients/vscode-extension/src/ipcClient.ts:98-103` declares `coding_mode?: CodingMode` on `SendMessageParams`.
  - `daemon/src/assistant_agent/api/schemas.py:234-243` defines `ChatRequest` with `model_config = ConfigDict(extra="forbid")` and **no** `coding_mode` field.
- **Recommended Fix:** **Task 17D (DONE)** — Removed `coding_mode` from `SendMessageParams` (`ipcClient.ts`), `protocol.ts`, `chatViewProvider.ts`, and `AgentPanelApp.tsx`. Live verified over `SO_PEERCRED` UDS (`fast`: `253` `reasoning_chunk`, `75` `content_chunk`; free cloud: `45` `reasoning_chunk`, `71` `content_chunk`; `0` HTTP `422`).

#### `BUG-02` — Zero true token/thinking SSE streaming across local & cloud providers (`0` `content_chunk` events) — **FIXED in 17B**
- **Component:** `daemon`
- **Repro Steps:**
  1. Direct probe: `POST http://127.0.0.1:8080/v1/chat/completions` with `model: "fast"`, `stream: true`, `enable_thinking: true`.
  2. Daemon WS probe: connect to `/ws/sessions/{id}` and send chat turns on `fast` and `cloud:nvidia_nim:nemotron-3-nano-omni-30b-a3b-reasoning`.
  3. Live Web UI probe in headless Chrome monitoring `Network.webSocketFrameReceived`.
- **Observed Evidence:** `runtime/test-artifacts/audit-17a/probe1-wire.json` & `probe2-webui.json`:
  - Direct `llama-swap` SSE **does** stream: `492` chunks with `delta.reasoning_content` (and `34` chunks with `delta.tool_calls` `{index: 0, id: "CQ2mXN..."}`).
  - Daemon `local_fast_thinking_chat` (`50534ms`): `['turn_started', 'reasoning_chunk', 'reasoning_done', 'assistant_message']` (`has_content_chunk: false`).
  - Daemon `local_fast_thinking_tool` (`41070ms`): `['connectors_resolved', 'turn_started', 'reasoning_chunk', 'reasoning_done', 'tool_call_started', 'tool_call_finished', 'tool_event', 'reasoning_chunk', 'reasoning_done', 'assistant_message']` (`has_content_chunk: false`).
  - Daemon `cloud_nemotron_3_nano_reasoning_chat` (`1854ms`) & tool (`6104ms`): `has_content_chunk: false`.
  - Real Chromium browser WS frames (`25` total): `['assistant_message', 'reasoning_chunk', 'reasoning_done', 'run_snapshot', 'tool_call_finished', 'tool_call_started', 'tool_event']` — **zero** `content_chunk`.
- **Root Cause:**
  - `daemon/src/assistant_agent/llm/client.py:236-333` (`LocalLLMClient.chat_completion`) sends a non-streaming `POST` (`stream` never set to `true`).
  - `daemon/src/assistant_agent/cloud/adapters.py:203-294` (`OpenAICompatibleAdapter.chat_completion`) and `:576-688` (`AnthropicMessagesAdapter.chat_completion`) send non-streaming `POST`s.
  - `daemon/src/assistant_agent/agent/orchestrator.py:4905-4921` emits `reasoning_chunk` + `reasoning_done` only **after** the entire response finishes; `:4950-4969` never emits `content_chunk` on normal final turns.
- **Recommended Fix:** **Task 17B** — **FIXED in 17B.** Added SSE streaming (`stream: true`) to `LocalLLMClient`, `OpenAICompatibleAdapter`, and `AnthropicMessagesAdapter` (parsing `reasoning_content`, `reasoning`, `reasoning_details`, inline/unclosed `<think>` tags, Anthropic `thinking_delta`/`text_delta`/`input_json_delta`, indexed `tool_calls`, mid-stream cancel, and interleaved `reasoning_content` preservation), wired live `reasoning_chunk` / `reasoning_done` / `content_chunk` emission in `orchestrator.py`, and fixed same-step vs cross-step joining in `ManagedRun`. Live-verified (`fast`: `147` `reasoning_chunk`, `61` `content_chunk`; `nemotron-3-nano`: `1345` `reasoning_chunk`, `34` `content_chunk`).

#### `BUG-03` — VSCodium `1.143.17232` rejects declared API proposal `scmInputBox` as non-existent — **FIXED in 17D**
- **Component:** `ide`
- **Repro Steps:**
  1. Launch `./vscode/bin/codium` with `--user-data-dir /tmp/codium-audit-17a`, `--extensions-dir runtime/vscode-extensions`, `--enable-proposed-api assistant-local.assistant-ide-agent`, `--log trace --verbose`, opening `/tmp/audit-17a-repo`.
  2. Inspect `codium-stdout.log` and `renderer.log`.
- **Observed Evidence:** `runtime/test-artifacts/audit-17a/codium-stdout.log:302` and `renderer.log:41`:
  `[error] Extension 'assistant-local.assistant-ide-agent' wants API proposal 'scmInputBox' but that proposal DOES NOT EXIST. Likely, the proposal has been finalized (check 'vscode.d.ts') or was abandoned.`
- **Root Cause:** `clients/vscode-extension/package.json:12-14` declares `"enabledApiProposals": ["scmInputBox"]`, which does not exist in VSCodium `1.143.17232`.
- **Recommended Fix:** **Task 17D (DONE)** — Removed `"enabledApiProposals": ["scmInputBox"]` AND the proposed `"scm/inputBox"` menu entry (which VSCodium `1.143.17232` flagged as requiring `contribSourceControlInputBoxMenu` + `--enable-proposed-api`) from `clients/vscode-extension/package.json`. Kept the stable `scm/title` sparkle button + Command Palette command with **zero proposed APIs**. Dropped `--enable-proposed-api` from `bin/assistant-ide` and `enable-proposed-api` from `scripts/install_ide.py`; updated `coding/doctor.py` `_check_ide_proposed_api()` to validate `argv.json` crash reporting disabled. Live verified in both untrusted and trusted VSCodium windows (`0` `ERR`/`scmInputBox`/`scm/inputBox` hits).

#### `BUG-04` — Extension fails to activate on untrusted workspaces (defeats Task 16B.2 Restricted Mode UX) — **FIXED in 17D**
- **Component:** `ide`
- **Repro Steps:**
  1. Launch `./vscode/bin/codium` with a fresh `--user-data-dir /tmp/codium-audit-17a` opening an untrusted repo `/tmp/audit-17a-repo`.
  2. Inspect `window1/exthost/exthost.log`.
- **Observed Evidence:** `runtime/test-artifacts/audit-17a/codium-state-logs.txt` (`window1/exthost/exthost.log` lines 140–185):
  `onStartupFinished` activated `vscode.debug-auto-launch`, `vscode.merge-conflict`, `esbenp.prettier-vscode`, and `PKief.material-icon-theme` — **`assistant-local.assistant-ide-agent` was never activated.**
- **Root Cause:** `clients/vscode-extension/package.json` omits `"capabilities": { "untrustedWorkspaces": { "supported": "limited" } }` (or `true`). By default VS Code / VSCodium suppresses extensions without explicit untrusted-workspace declarations in Restricted Mode.
- **Recommended Fix:** **Task 17D (DONE)** — Added `"capabilities": { "untrustedWorkspaces": { "supported": "limited", "description": "..." } }` to `clients/vscode-extension/package.json`. Live verified in VSCodium `1.143.17232`: `exthost.log` activated `assistant-local.assistant-ide-agent` on `onStartupFinished`, and `Assistant Agent` Output channel logged `trusted=false` (untrusted probe) and `trusted=true` (trusted probe) with `0` extension errors.

---

### P1 — High

#### `BUG-05` — IDE hardcodes `reasoning_effort: "medium"` and never reconciles on model switch — **FIXED in 17D**
- **Component:** `ide`
- **Repro Steps:** Open IDE Agent panel, switch to `fast` (`toggle: off/on`) or any cloud model (`thinking_mode: none`), send a message.
- **Observed Evidence:** `AgentPanelApp.tsx:883` unconditionally includes `reasoning_effort: reasoningEffort` (`"medium"` by default) in every `sendMessage` RPC. Probe 1 (`local_fast_ide_effort_medium`, `6589ms`) confirmed daemon silently fell back to `default_thinking="off"` (`reasoning_len=0`), ignoring the mismatched value.
- **Root Cause:** `clients/vscode-extension/webview/AgentPanelApp.tsx:123` initializes `useState<ThinkingLevel>("medium")`; `:661-675` (`handleSelectProfile`) never calls `reconcileThinkingLevel`; `:883` sends `reasoning_effort` unconditionally instead of gating on `getModelThinkingOptions(activeModel)` like `web/src/hooks/useChatSession.ts:1402-1407, 1483-1489`.
- **Recommended Fix:** **Task 17D (DONE)** — Reused `getModelThinkingOptions` / `reconcileThinkingLevel` from `@assistant-agent/ui` inside `AgentPanelApp.tsx` on bootstrap, session switch, `session_updated`, and model switch; omitted `reasoning_effort` when unsupported (`bridge.test.tsx`).

#### `BUG-06` — IDE `ipcClient.ts` does not parse FastAPI HTTP `422` validation `detail` arrays — **FIXED in 17D**
- **Component:** `ide`
- **Repro Steps:** Trigger any HTTP `422` from daemon over UDS (such as `BUG-01`).
- **Observed Evidence:** FastAPI returns `{"detail":[{"type":"extra_forbidden","loc":["body","coding_mode"],"msg":"Extra inputs are not permitted","input":"ask"}]}`.
- **Root Cause:** `clients/vscode-extension/src/ipcClient.ts:210-224` (`parseError`) only checks `typeof parsed.detail === "string"` or non-array object `detailObj?.message`, so arrays fall through to raw JSON text.
- **Recommended Fix:** **Task 17D (DONE)** — Formatted `Array.isArray(parsed.detail)` items as `loc.join("."): msg` in `ipcClient.ts` (`ipcClient.test.ts`; live-confirmed on `DaemonIpcError: body.model_profile: Extra inputs are not permitted`).

#### `BUG-07` — IDE WebView event loop, autocomplete props, and run reattach severely lag behind Web UI — **FIXED in 17D**
- **Component:** `ide`
- **Repro Steps:** Diff `clients/vscode-extension/webview/AgentPanelApp.tsx` against `web/src/hooks/useChatSession.ts`.
- **Observed Evidence (Code Diff):**
  1. `AgentPanelApp.tsx:530` concatenates `reasoning_chunk` as `(prev ?? "") + text` whereas `useChatSession.ts:904` uses `prev ? prev + "\n\n" + text : text` (step boundaries smash together in IDE).
  2. `AgentPanelApp.tsx:427-634` omits handlers for `subagent_batch_started`, `subagent_status`, `subagent_batch_completed`, `browser_subagent_step`, `connectors_resolved`, `context_compacted`, `orchestrator_settings_updated`, and `local_model_busy` conflict state.
  3. `AgentPanelApp.tsx:877-911` sends via blocking HTTP `sendMessage` RPC and clears `liveContent`/`liveReasoning`/`liveToolTrace` in `finally`, racing with WS `assistant_message` (`:602-615`); also never calls `/sessions/{id}/run` on session switch/reload to reattach active runs.
  4. `AgentPanelApp.tsx:1416-1424` hardcodes `availableSkills={[]}`, `connectors={[]}`, `slashCommands={[]}`, `webLlmStatus={null}` (breaking `@connector` and `/` autocomplete in IDE).
- **Root Cause:** Divergent ad-hoc state loop in `AgentPanelApp.tsx` instead of shared event reducer/helpers in `packages/agent-ui`.
- **Recommended Fix:** **Task 17D (DONE)** — Wired `appendReasoningDelta`, incremental `content_chunk`, `subagent_batch_started` / `subagent_status` / `subagent_batch_completed`, `browser_subagent_step`, `connectors_resolved`, `context_compacted`, `orchestrator_settings_updated`, `local_model_busy`, `getSessionRun` active-run reattach, non-clobbering `finally`, and live `connectors`/`availableSkills`/`slashCommands`/`webLlmStatus` over UDS IPC (`ipcClient.test.ts`, `bridge.test.tsx`).

#### `BUG-08` — Cloud models have thinking controls hardcoded OFF & parser omits `reasoning_details` / unclosed `<think>` — **FIXED in 17B/17C**
- **Component:** `daemon` + `agent-ui`
- **Repro Steps:** Query `GET /models` for any cloud model with `supports_reasoning: true` (e.g. `nemotron-3-nano-omni-30b-a3b-reasoning`, `glm-5.3-flash`, `qwen4-35b-a3b`); inspect composer thinking controls.
- **Observed Evidence:** `runtime/test-artifacts/audit-17a/preflight-inventory.json`: all `14` reasoning-capable NVIDIA NIM models return `"supports_reasoning": true, "thinking_mode": "none", "thinking_options": []`.
- **Root Cause:**
  - `daemon/src/assistant_agent/api/routers/models.py:224-226` hardcodes `supports_reasoning_effort=False, reasoning_efforts=[], thinking_mode="none", thinking_options=[]` for all cloud models.
  - `daemon/src/assistant_agent/cloud/adapters.py:172-201` ignores `reasoning_effort` / `enable_thinking`.
  - `daemon/src/assistant_agent/llm/client.py:38-59` (`extract_reasoning_and_content`) handles `reasoning_content`, `reasoning`, and closed `<think>...</think>` blocks only — does not parse `reasoning_details` arrays or unclosed `<think>` tags.
  - `packages/agent-ui/src/components/chat/ChatComposer.tsx:322` forces `const thinkingOptions = isCloudModel ? [] : getThinkingOptions(activeModel);` and renders thinking selector inside the `+` menu (`:1327`).
- **Recommended Fix:** **Task 17B (DONE)** (added `resolve_cloud_thinking_config` using `provider.adapter`, exposed `thinking_mode`/`thinking_options` in `GET /models`, forwarded effort/thinking params only when supported, and upgraded `extract_reasoning_and_content` for `reasoning_details` & unclosed `<think>`) and **Task 17C (DONE)** (removed `isCloudModel ? []` suppression in `ChatComposer.tsx`; exported shared `getModelThinkingOptions` & `reconcileThinkingLevel` from `@assistant-agent/ui`).

#### `BUG-09` — Legacy global `active_workspace` (`calculator`) leaks onto Web UI `/chat` & is mutated by IDE/daemon — **FIXED in 17B/17C/17D**
- **Component:** `daemon`, `web`, `ide`
- **Repro Steps:** Open `http://127.0.0.1:8787/chat` in Chromium with no session selected (or a Web session with `workspace_path: null`).
- **Observed Evidence:** `runtime/test-artifacts/audit-17a/probe2-webui.json` (`fresh_chat_workspace_leak: {"text":"calculator","title":"Active workspace: /home/shivam/Desktop/calculator"}`), visible in `chat-fresh-1920.png`, `chat-local-4b-1920.png`, `chat-cloud-1920.png`, `chat-orchestrator-1920.png`, and `settings-workspace-1920.png`.
- **Root Cause:** `web/src/App.tsx:65` passes `chat.codingPolicy?.active_workspace ?? null` instead of `chat.activeWorkspacePath` into `ChatWorkspace.tsx:420-422, 538`. Global `active_workspace` is also still persisted in `runtime/coding_policy.json` and read/mutated across 12+ files (see Section 3 checklist).
- **Recommended Fix:** **Task 17B (DONE)**, **Task 17C (DONE)**, and **Task 17D (DONE)** — Removed global `active_workspace` from `chatViewProvider.ts`, `AgentPanelApp.tsx`, `packages/agent-ui/src/types.ts`, `daemon/src/assistant_agent/api/schemas.py`, `daemon/src/assistant_agent/api/routers/coding.py`, and `web/tests/WorkspaceSettingsPage.test.tsx`. `PATCH /coding/policy` with `active_workspace` now returns HTTP `422` (`0` stale references; only `_LEGACY_IGNORED_POLICY_KEYS` remains in `policy_store.py`).

#### `BUG-10` — Duplicate `ASSISTANT TOOL STEP` + `ASSISTANT Generating...` header during live cloud/local tool turns — **FIXED in 17C**
- **Component:** `agent-ui`
- **Repro Steps:** Watch `/chat` mid-turn while an agent executes tool calls and transitions to its next step.
- **Observed Evidence:** `runtime/test-artifacts/audit-17a/chat-fresh-1920.png` clearly shows two stacked blocks simultaneously: `ASSISTANT TOOL STEP` (`Thinking▸`, `Tool Calls (2)▸`) **directly above** `ASSISTANT Generating...` (`Thinking...▸`, `Tool Calls (2)▸`) for the exact same turn.
- **Root Cause:** `packages/agent-ui/src/components/chat/chatUtils.ts:544-635` flushes intermediate assistant tool stubs (`isIntermediateOnly: true`) while `MessageList.tsx:185-237` simultaneously renders the `sending` live-streaming card containing the same `liveToolTrace`.
- **Recommended Fix:** **Task 17C (DONE)** (`MessageList.tsx` suppresses trailing `isIntermediateOnly` entry while `sending` and merges any missing `call_id`s into the single live assistant card; live-verified `saw_duplicate_tool_step: false` on both `fast` and cloud).

#### `BUG-11` — 55 missing CSS class definitions after Task 16C.2 retirement of `web/src/styles.css` — **FIXED in 17C**
- **Component:** `web` / `agent-ui`
- **Repro Steps:** Load `/chat` in Chromium after any turn completes (`chat-local-4b-1920.png`, `chat-cloud-1920.png`).
- **Observed Evidence:**
  - `Copy`, `Edit`, `Regenerate`, `Branch` render as raw browser-default gray `<button>`s jammed together with zero gap.
  - `Upload Image | Attach local path | Attach Path` renders unstyled above the textarea.
  - `ThinkingDropdown` and `ToolCallsDropdown` lost card borders, padding, dot pulses, and nested section styles.
  - Automated audit across `web/src/styles/*.css`, `packages/agent-ui/src/styles/*.css`, and `clients/vscode-extension/webview/*.css` found:
    - `MessageActions.tsx`: **12 missing** (`msg-action-btn`, `msg-action-icon`, `msg-actions-bar`, `msg-edit-actions`, `msg-edit-box`, `msg-edit-confirm-actions`, `msg-edit-confirm-bar`, `msg-edit-confirm-text`, `msg-edit-error`, `msg-edit-textarea`, `msg-inline-confirm`, `pill-stopped`).
    - `ChatComposer.tsx`: **19 missing** (`attachment-chip-label`, `attachment-chips`, `composer-chip-connector`, `composer-chip-pinned`, `composer-chip-skill`, `stt-error-banner`, `stt-notice-banner`, `text-input-compact`, `upload-error-text`, `vision-attachment-bar`, `vision-attachment-controls`, `web-llm-routing-pill`, `web-llm-routing-warn-btn`, `workspace-chip`, `workspace-chip-meta`, `workspace-chip-name`, `workspace-chip-repo`, `workspace-chips-strip`, `workspace-repo-row`).
    - `ThinkingDropdown.tsx`: **3 missing** (`thinking-body`, `thinking-chevron`, `thinking-label`).
    - `ToolCallsDropdown.tsx`: **21 missing** (`duration-tag`, `thinking-chevron`, `thinking-dot`, `thinking-dot-pulse`, `tool-activate-chip`, `tool-activate-duration`, `tool-activate-label`, `tool-activate-wrap`, `tool-call-item`, `tool-call-left`, `tool-call-nested`, `tool-call-right`, `tool-call-toggle`, `tool-calls-dropdown`, `tool-calls-failed-badge`, `tool-calls-list`, `tool-calls-title`, `tool-chevron`, `tool-output-expand-bar`, `tool-sub-section`, `tool-sub-toggle`).
- **Root Cause:** Task 16C.2 deleted `web/src/styles.css` without migrating those shared component styles into `packages/agent-ui/src/styles/chat-base.css` or `web/src/styles/chat.css`.
- **Recommended Fix:** **Task 17C (DONE)** (restored all 55 class styles using `--agent-*` semantic tokens in `packages/agent-ui/src/styles/agent-ui.css` so both Web UI and IDE inherit them; enforced via automated CSS class coverage test in `Phase17cUi.test.tsx`).

#### `BUG-12` — `last_model_available` false-negative when `last_model_id` is `null` & `session_updated` clobbers `selectedProfile` — **FIXED in 17B/17C**
- **Component:** `daemon`, `web`
- **Repro Steps:** Inspect `GET /sessions` for legacy session `4e0a03ef-b2bd-4f9d-9c6b-6baf439dd6b5` (`model_profile: "cloud:nvidia_nim:nemotron-3-ultra-550b-a55b"`, `last_model_id: null`).
- **Observed Evidence:** `GET /sessions` returned `avail=False` even though `cloud:nvidia_nim:nemotron-3-ultra-550b-a55b` is present and `healthy` in `GET /models`.
- **Root Cause:**
  - `daemon/src/assistant_agent/api/routers/sessions.py:173-174` computes `_is_model_id_available(st, last_model_id)` directly on `None`, returning `False` instead of evaluating `last_model_id or rec.model_profile`.
  - `web/src/hooks/useChatSession.ts:1037-1041` handles `session_updated` by calling `setSelectedProfile(incoming.model_profile)` instead of `incoming.last_model_id || incoming.model_profile`, clobbering an explicit model selection.
- **Recommended Fix:** **Task 17B (DONE)** (`sessions.py` evaluates `last_model_id or rec.model_profile`) and **Task 17C (DONE)** (`useChatSession.ts` prefers `incoming.last_model_id || incoming.model_profile`).

#### `BUG-13` — Telegram live state is `unconfigured` (`has_token: true`, `allowed_user_ids: []`) & split-save UX + no config reload — **FIXED in 17B/17C** (user must add ID & enable)
- **Component:** `connector` / `daemon` / `web`
- **Repro Steps:**
  1. Call `GET /telegram/status` and `POST /telegram/test-ping` (no mutations, no second `getUpdates` poller).
  2. Visit `/settings/telegram` live (`runtime/test-artifacts/audit-17a/settings-telegram-1920.png`).
- **Observed Evidence:** `runtime/test-artifacts/audit-17a/probe4-connectors.json` & `probe2-webui.json`:
  - `GET /telegram/status`: `{"configured":false,"has_token":true,"token_hint":"...jdvw","enabled":false,"running":false,"state":"unconfigured","bot_username":null,"allowed_user_ids":[],"default_model_id":null,"default_coding_mode":"ask","last_error":null,"active_chat_count":0}`.
  - `POST /telegram/test-ping`: HTTP `200 {"ok":false,"sent_to":[],"error":"No allowed_user_ids configured in Telegram whitelist."}`.
  - `journalctl --user -u assistant-agent-daemon.service`: zero `409 Conflict` or polling errors (daemon never started polling because `enabled=false` and `allowed_user_ids=[]`).
  - `runtime/credentials/telegram.json` (`0600`, `200` bytes, mtime `2026-12-21 20:46:48`) was NOT read or touched.
- **Root Cause:**
  - `web/src/pages/settings/TelegramSettingsPage.tsx:217-227, 502-508, 622-629`: **Group 2** has its own `Save Token` button (`tokenOnly: true`), **Group 3** (`Allowed Telegram User IDs` -> `Add ID`) only mutates React draft state with **no** save button or unsaved indicator, and `Save Configuration` is buried in **Group 4** (`Session Defaults`). Users easily save the token without persisting their user ID whitelist or `enabled` toggle.
  - `daemon/src/assistant_agent/telegram/store.py:210-213`: `TelegramConfigStore.get()` caches `self._config` loaded once at daemon startup with no mtime-based reload if `telegram.json` is edited externally on disk.
- **Recommended Fix:** **Task 17C (DONE)** (added live unsaved-changes banner with `Save Now`, `Unsaved` whitelist badge, and single `Save Configuration` action on `TelegramSettingsPage.tsx`) and **Task 17B (DONE)** (added mtime-based reload in `TelegramConfigStore.get()`/`update()` — **user** must supply/save their numeric Telegram user ID and enable polling via the Web UI).

#### `BUG-14` — Unhealthy/dead NVIDIA NIM catalog models advertised as `healthy` until first user failure — **FIXED in 17B**
- **Component:** `daemon` / `connector`
- **Repro Steps:** Send chat turns to `cloud:nvidia_nim:glm-5.3-flash` and `cloud:nvidia_nim:nemotron-3.5-decision-8b` (both listed `health_status: "healthy"` in pre-flight `GET /models`).
- **Observed Evidence:** `runtime/test-artifacts/audit-17a/probe1-wire.json` & `settings-models-960.png`:
  - `glm-5.3-flash`: hung `>120s` in Probe 4, then entered `cooling_down (retry in 103s)`.
  - `nemotron-3.5-decision-8b`: returned HTTP `404: 404 page not found`, auto-deprecated by `cloud/router.py:802-804`, vanished from `GET /models`, and next call failed in `16ms` with misleading message `"disabled or not allowed for direct chat."`
  - `/settings/models` showed `Healthy: 14 | Cooling/Limited: 1 | Deprecated: 1` afterward.
- **Root Cause:** Discovered catalog models default to optimistic `healthy` without distinguishing `unverified` vs live-probed `healthy`; `404` deprecation leaves no user-facing explanation on subsequent turn errors other than `"disabled or not allowed for direct chat."`
- **Recommended Fix:** **Task 17B (DONE)** (unprobed cloud models now default to `"unverified"` until first live success, remain eligible for consult, and deprecated models return explicit `"deprecated (upstream 404)"` errors instead of generic disabled messages; live-verified `nemotron-3-nano` transitioned `"unverified"` -> `"healthy"` after real turn).

---

### P2 — Polish & Layout

#### `BUG-15` — Web UI `/chat` auto-jumps to any running session on mount even if user opened `/chat` for a new chat — **FIXED in 17C**
- **Component:** `web`
- **Observed Evidence:** `runtime/test-artifacts/audit-17a/chat-fresh-1920.png` — navigating to `/chat` while Probe 4's `Audit-17A Probe4 GitHub` cloud run was executing automatically redirected the user into that unrelated session.
- **Root Cause:** `web/src/hooks/useChatSession.ts:450-457` (`initialActiveRunAttachedRef` navigates to `/chat/{running.session_id}` on mount whenever `activeRuns` contains a running session).
- **Recommended Fix:** **Task 17C (DONE)** (bare `/chat` no longer auto-redirects into an unrelated running session on mount; reattach still runs on `/chat/:sessionId`, sidebar click, and busy-banner click).

#### `BUG-16` — `vision-attachment-bar` permanently clutters composer whenever a vision-capable model is selected — **FIXED in 17C**
- **Component:** `agent-ui`
- **Observed Evidence:** `chat-fresh-1920.png`, `chat-local-4b-1920.png`, `chat-cloud-1920.png`, `chat-orchestrator-1920.png` all permanently display `Upload Image | Attach local path (e.g. runtime/s | Attach Path` above the textarea (compounded by missing CSS in `BUG-11`).
- **Root Cause:** `packages/agent-ui/src/components/chat/ChatComposer.tsx:998-1044` renders `.vision-attachment-bar` inline whenever `supportsVision` is true instead of tucking it behind the `+` menu (only showing attached thumbnail chips inline).
- **Recommended Fix:** **Task 17C (DONE)** (moved image path attach controls into the `+` popover menu; only compact attachment chips render inline when images are attached).

#### `BUG-17` — Streaming `Thinking...▸` button flashes during generation even when thinking is `off` — **FIXED in 17C**
- **Component:** `agent-ui`
- **Observed Evidence:** `runtime/test-artifacts/audit-17a/probe2-webui.json` (`local_4b.turn.mid_state.thinkingBtn: ["Thinking...▸"]`, `final_state.thinkingBtn: []`).
- **Root Cause:** `packages/agent-ui/src/components/chat/MessageList.tsx:191` unconditionally renders `<ThinkingDropdown reasoningContent={liveReasoning} isStreaming={true} />` whenever `sending` is true, even if no reasoning chunk has arrived and the model's thinking toggle is `off`.
- **Recommended Fix:** **Task 17C (DONE)** (`MessageList.tsx` renders streaming `<ThinkingDropdown>` only when `mergedLiveReasoning` is non-empty; live-verified `saw_phantom_thinking: false` on `fast` with thinking `off`).

#### `BUG-18` — Error banner hardcodes `"Local Inference / Daemon Diagnostic:"` prefix even on cloud errors — **FIXED in 17C**
- **Component:** `web`
- **Observed Evidence:** `web/src/components/chat/ChatWorkspace.tsx:571`.
- **Recommended Fix:** **Task 17C (DONE)** (updated to neutral `"Inference / Daemon Error:"` in `ChatWorkspace.tsx`).

#### `BUG-19` — Deleting a session does not clear orphaned in-memory `browser_service.active_run` — **FIXED in 17B**
- **Component:** `daemon`
- **Observed Evidence:** `runtime/test-artifacts/audit-17a/probe4-connectors.json` (`browser.doctor.status.active_run` still referenced deleted session `6bbe54ee-2726-4912-932b-ebddd2bcfc64` with `status: "awaiting_approval"`).
- **Root Cause:** `daemon/src/assistant_agent/api/routers/sessions.py:671-676` deletes from SQLite without notifying `st.browser_service` or `st.run_manager`.
- **Recommended Fix:** **Task 17B (DONE)** (`BrowserService.clear_session_runs(session_id)` clears matching runs, `_active_run_id`, and `_session_allowed_domains` on `DELETE /sessions/{id}`).

#### `BUG-20` — Minor IDE & responsive polish items — **FIXED in 17C/17D**
- **Component:** `ide`, `web`
- **Observed Evidence:**
  1. `clients/vscode-extension/package.json:41-47` declares an empty `activitybar` container `assistantAgentActivity` with no views attached.
  2. `runtime/test-artifacts/audit-17a/settings-models-960.png`: collapsed horizontal settings tab bar clips `"Browser Gov"` on the right edge (scrollable).
  3. `runtime/test-artifacts/audit-17a/activity-960.png`: `CHAT` column wraps to 1–2 words per line at `960px` width inside the scrollable table wrapper.
  4. `runtime/test-artifacts/audit-17a/settings-connectors-1920.png`: `Shivamweb.dev` row action buttons wrap to a second line while `Shivam.dev` stays single-line.
- **Recommended Fix:** **Task 17D (DONE)** (removed dead `assistantAgentActivity` container from `clients/vscode-extension/package.json`) and **Task 17C (DONE)** (tightened `960px` settings tab padding, added `180px` `min-width` on `/activity` `CHAT` column, and kept Google/GitHub account row actions single-line aligned at `1920px`).

---

## 3. Legacy Code & Data Retirement Checklist (`active_workspace`)

Safe to retire in **Task 17B** (daemon) + **Task 17C** (Web UI / `agent-ui`) + **Task 17D** (IDE) **without touching `runtime/credentials/`**. Per-session `workspace_path` + recursive `allowed_directories` replaces every site below:

| File | Lines | Current Role | Retirement Action |
|---|---|---|---|
| `runtime/coding_policy.json` | `"active_workspace"` | Stale global value `"/home/shivam/Desktop/calculator"` | **DONE in 17B** — atomically removed (`0600`). |
| `daemon/src/assistant_agent/coding/policy_store.py` | `215` | `CodingPolicy.active_workspace: str \| None` field | **DONE in 17B** — removed field; added to `_LEGACY_IGNORED_POLICY_KEYS`. |
| `daemon/src/assistant_agent/api/schemas.py` | `1979, 1993` | `CodingPolicyResponse` / `UpdateCodingPolicyRequest` | **DONE in 17B/17D** — removed from both response and request (`PATCH` returns HTTP `422`). |
| `daemon/src/assistant_agent/api/routers/sessions.py` | `206-234, 552` | `_maybe_update_active_workspace(st, req.cwd)` called on `POST /sessions` | **DONE in 17B** — deleted helper & call site; per-session `workspace_path` only. |
| `daemon/src/assistant_agent/api/routers/coding.py` | `452` | Fallback `or cfg.active_workspace` | **DONE in 17B/17D** — removed fallback and transitional `changes.pop`. |
| `daemon/src/assistant_agent/agent/orchestrator.py` | `2450, 2535, 2554, 2605, 2609, 2632, 2645-2646, 2803, 2805, 6660` | Legacy fallback after session `workspace_path` & `allowed_directories` | **DONE in 17B** — removed global fallbacks; renamed `_is_inside_session_workspace`; `tools.activate` uses `"session_workspace"`. |
| `daemon/src/assistant_agent/agent/prompts.py` | `127` | Mentions `` `active_workspace` `` | **DONE in 17B** — updated to session `workspace_path`. |
| `daemon/src/assistant_agent/telegram/service.py` | `482, 709, 718, 754` | `/workspace` command reads/writes global `active_workspace` | **DONE in 17B** — `/workspace` scoped to active Telegram session `workspace_path`. |
| `packages/agent-ui/src/types.ts` | `599, 611` | `active_workspace` on TS policy types | **DONE in 17D** — deleted `@deprecated active_workspace` property from both interfaces. |
| `web/src/App.tsx` | `65` | Passes `chat.codingPolicy?.active_workspace ?? null` to `ChatPage` | **DONE in 17C** — passes `chat.activeWorkspacePath`. |
| `web/src/hooks/useWorkspaceActions.ts` | `63, 85` | Fallback to `codingPolicy?.active_workspace` | **DONE in 17C** — uses `activeWorkspacePath` only. |
| `web/src/pages/settings/WorkspaceSettingsPage.tsx` | `74, 135-140, 590, 604, 619` | Global Active Workspace input, Set/Clear buttons, pill highlight | **DONE in 17C** — removed global input/buttons; clarified per-session workspace scoping. |
| `clients/vscode-extension/src/chatViewProvider.ts` | `181-183` | Mutates global `body.active_workspace = folder` on workspace open | **DONE in 17D** — ensures `allowed_directories` + session `workspace_path` only. |
| `clients/vscode-extension/webview/AgentPanelApp.tsx` | `802, 1120-1121` | `handleSyncWorkspace` patches global `active_workspace`; `workspaceSynced` compares against it | **DONE in 17D** — syncs against `activeSession?.workspace_path` and `allowed_directories`. |

---

## 4. Non-Credential State Side Effects Noted During Audit
- Probe 4's read-only `POST /browser/doctor` (`http://127.0.0.1:30427/`) and `https://example.com` domain-approval probe appended `127.0.0.1` and `example.com` entries to `runtime/browser_policy.json` visit history (`example.com` was **not** added to allowlist; approval was immediately denied `deny_once`).
- Probe 1's live request to NVIDIA NIM deprecated `cloud:nvidia_nim:nemotron-3.5-decision-8b` (due to upstream HTTP `404`) and cooled down `cloud:nvidia_nim:glm-5.3-flash` (due to upstream timeout) via the daemon's built-in circuit breaker (`cloud/router.py:802-849`).
- All temporary audit chat sessions and approvals were deleted cleanly; **no** audit script or agent edit touched `runtime/credentials/` or `runtime/vscode-data/User/settings.json`. However, **two daemon-initiated atomic writes** occurred naturally inside `runtime/credentials/` during the real live probes (both retained `0600` permissions, directory remained `0700`):
  - `runtime/credentials/cloud_providers.json` (`21:04:10.347609990`): daemon's `cloud/router.py:802-804` (`_mark_model_deprecated`) persisted `deprecated=true` for `cloud:nvidia_nim:nemotron-3.5-decision-8b` after NVIDIA NIM returned HTTP `404`.
  - `runtime/credentials/google_token_dev.json` (`21:05:33.441053966`): `@google` MCP performed a routine OAuth access-token refresh during the read-only `google.gmail_list` probe (previous token mtime was `2026-12-17`).
  - All other 10 credential files (including `telegram.json`, `github_*`, `google_accounts.json`, `google_client_secret.json`, `web_llm.json`, and the other 4 `google_token_*.json`) kept exact pre-flight permissions and nanosecond timestamps.
