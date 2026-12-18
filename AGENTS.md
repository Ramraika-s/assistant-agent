# AGENTS.md — `assistant-agent` (Local-First Linux AI Agent)

## 1. Mission & Target Host
Build a self-contained, local-first AI agent daemon for Fedora Linux and KDE Plasma (Wayland) using a Hub-and-Spoke architecture:
`llama-server` (source-built, Vulkan + Zen 4 LTO) + `llama-swap` -> Core Daemon + Policy Gatekeeper -> MCP Tool Servers -> Thin Clients.

**Target Hardware & OS:**
- **Laptop:** HP EliteBook 845 14-inch G11
- **CPU / iGPU:** AMD Ryzen 7 8840HS (Zen 4, 8C/16T, AVX-512) + Radeon 780M (`gfx1103`, RDNA3)
- **RAM:** 32 GiB (30.6 GiB usable, shared unified memory with iGPU)
- **OS:** Fedora Linux 45 (`fc45.x86_64`), SELinux enforcing, `dnf5`, `systemd --user`, rootless Podman
- **Desktop:** KDE Plasma 6.8+ on **Wayland** (Qt 6, Frameworks 6, PipeWire, D-Bus, Polkit)

---

## 2. Hard Invariants (NEVER VIOLATE)

1. **Local-First, Zero Silent Cloud Fallbacks:**
   - All LLM inference runs locally via `llama-server` / `llama-swap` bound to `127.0.0.1`.
   - NEVER add silent fallbacks to cloud LLM APIs. If local inference is down or unreachable, fail loudly with an explicit error.
   - Outbound network requests are permitted ONLY inside explicit, user-visible tools (`mcp-web-search`, `mcp-browser`).

2. **Wayland, PipeWire & SELinux Native Only:**
   - NEVER introduce X11-only tools or assumptions (`xdotool`, `xclip`, `xsel`, `DISPLAY`, `xrandr`, X11 keygrabs).
   - Use Wayland/Fedora native interfaces: KDE D-Bus (`org.kde.*`, `org.freedesktop.*`), KRunner D-Bus, `wl-clipboard`, XDG Desktop Portals, and PipeWire (`pw-record`, `pw-play`).
   - Respect SELinux enforcing mode (`:Z` / `:z` bind-mount labels on rootless Podman volumes; never suggest disabling SELinux).

3. **Deterministic Tiered Policy Gatekeeper:**
   - Every tool call MUST pass through deterministic policy logic in `daemon/src/assistant_agent/policy/` before execution; the LLM never self-polices.
     - **Tier 0 (Read-Only):** Auto-runs without prompt (`systemctl status`, `journalctl`, `dnf5 check-update`, `git status`, file search/read, `browser_snapshot`, explicit web search).
     - **Tier 1 (Local Write / State Change):** Produces a dry-run preview/diff and requires explicit user approval before running.
     - **Tier 2 (Privileged / Destructive):** Requires explicit user approval AND invokes `pkexec` (native KDE Polkit prompt). NEVER configure passwordless `sudo`, never cache passwords, and never use `sudo -S`.
   - Persist every tool request, policy tier, approval outcome, and execution result to the SQLite audit log.

4. **Strict Binding, Sandboxing & Repo Hygiene:**
   - Bind inference, daemon HTTP/WebSocket, and SearXNG strictly to `127.0.0.1` or `runtime/*.sock`. Never bind to `0.0.0.0`.
   - Playwright MCP MUST run against an isolated browser profile under `runtime/browser-profile/`. Never touch the user's primary browser profile.
   - File tools MUST enforce an explicit directory allowlist and resolve symlinks (`Path.resolve()`) before access.
   - `llama.cpp/`, `models/`, `bin/`, and `runtime/` live inside the project root for self-containment and MUST stay strictly gitignored—NEVER force-add (`git add -f`) anything inside them.

5. **Memory & Battery Discipline:**
   - Keep active AI memory under ~10–12 GiB so Fedora, KDE, browsers, and containers never thrash zram.
   - Load models on demand via `llama-swap` and unload automatically after idle timeout.

---

## 3. Repository Layout (Strict Phase Ownership)

Create or modify ONLY files belonging to the currently active phase and task.

```text
assistant-agent/
├── AGENTS.md                 # This contract
├── .gitignore                # Strictly ignores llama.cpp/, models/, bin/, runtime/, caches
├── docs/
│   ├── architecture.md       # System design & protocol notes
│   └── phases.md             # Phase status, build flags, and benchmark logs
├── llama.cpp/                # [GITIGNORED] Phase 1: upstream llama.cpp clone & build/
├── models/                   # [GITIGNORED] Phase 1+: user-downloaded GGUF weights
├── bin/                      # [GITIGNORED] Phase 1+: installed llama-swap & symlinks to llama.cpp/build/bin/*
├── runtime/                  # [GITIGNORED] Phase 2+: SQLite DBs, logs, isolated browser profile, sockets
├── infra/
│   ├── llama-cpp/            # Phase 1: tuned Vulkan + Zen 4 LTO build script
│   ├── llama-swap/           # Phase 1: llama-swap YAML config (127.0.0.1, idle unload)
│   ├── systemd/              # Phase 1, 2, 4: systemd --user unit & timer templates
│   └── podman/               # Phase 3: rootless Podman quadlets/compose (SearXNG, sandbox)
├── daemon/                   # Phase 2: Python 3.13+ (uv), FastAPI, policy engine, SQLite audit
│   ├── pyproject.toml
│   ├── src/assistant_agent/
│   └── tests/
├── mcp_servers/              # Isolated MCP tool servers
│   ├── fedora_sys/           # Phase 2: systemd, journalctl, dnf5, disk, network, battery
│   ├── dev_ops/              # Phase 2: git, rootless podman
│   ├── files_rag/            # Phase 3: allowlisted files + SQLite FTS5 / sqlite-vec
│   └── kde_wayland/          # Phase 4: D-Bus KWin, Klipper, notifications
├── web/                      # Phase 2: TypeScript + React (pnpm + Vitest) local Web UI
├── clients/
│   ├── krunner/              # Phase 4: KRunner D-Bus runner + StatusNotifier tray
│   └── voice/                # Phase 5: PipeWire + whisper.cpp + Kokoro/Piper push-to-talk
└── scripts/                  # Auditable verification & benchmark scripts
```

---

## 4. Tech Stack & Verification Commands

- **Inference (`llama.cpp`):** Built from source in `./llama.cpp` with Vulkan (`RADV`), Zen 4 native CPU tuning (`-DGGML_NATIVE=ON`), and LTO (`-DGGML_LTO=ON`), exposed via `./bin/`.
- **Python (`daemon/`, `mcp_servers/`):** Python 3.13+, `uv`
  - `uv run ruff check . && uv run ruff format --check .`
  - `uv run pytest -q`
- **Frontend (`web/`):** TypeScript, `pnpm`, Vitest
  - `pnpm typecheck && pnpm lint && pnpm test --run`
- **Shell scripts (`scripts/`, `infra/`):**
  - `bash -n <script>` and `shellcheck <script>` (if installed)

---

## 5. Mandatory IDE Agent Protocol

Follow this exact sequence for EVERY task:

### Step 1 — Scope Lock (Before Any Edit or Command)
1. State the active **Phase** and **Task ID**.
2. List the **exact files** to create or modify.
3. Do NOT touch, reformat, or "clean up" any file outside that list.
4. Do NOT scaffold future-phase directories or speculative abstractions.

### Step 2 — Terminal Command Discipline (User Approves Step-by-Step)
- Propose short, single-purpose terminal commands—avoid chained mega-one-liners so the user can review each command cleanly.
- NEVER silently run `sudo dnf`, edit `/etc`, enable/start `systemd` units, or overwrite `~/.config` files. Print the exact host command and let the user run or explicitly confirm it.

### Step 3 — Mandatory Verification & Hygiene Output
After completing the task, run and report verbatim output for:
1. All task-specific verification commands.
2. Relevant linters/tests for touched packages.
3. Git scope check:
   ```bash
   git status --short
   git diff --stat
   ```
   Confirm **zero unrelated files** were modified and **zero gitignored artifacts** (`llama.cpp/`, `models/`, `bin/`, `runtime/`) appear as untracked.

### Step 4 — Stop Rules
- If any verification check fails twice, **STOP**. Report exact stderr and root cause—never weaken tests, skip checks, or bypass safety rules.
- Stop after verification and wait for user review/commit before moving to the next task.

---

## 6. Phase Checklist
- [ ] **Phase 0:** Repo bootstrap (`AGENTS.md`, `.gitignore`, `docs/`)
- [ ] **Phase 1:** Source-built Vulkan + Zen 4 LTO `llama.cpp` + `llama-swap` + `systemd --user` + 780M benchmark
- [ ] **Phase 2:** Core Daemon + Policy Gatekeeper + SQLite Audit + `mcp-fedora-sys` + `mcp-dev` + Local Web UI
- [ ] **Phase 3:** Playwright MCP (isolated profile) + SearXNG (rootless Podman) + `mcp-files-rag`
- [ ] **Phase 4:** `mcp-kde-wayland` + KRunner D-Bus + Approve/Deny notifications + Tray + `systemd --user` timers
- [ ] **Phase 5:** Push-to-talk Voice (`PipeWire` + `whisper.cpp` + `Kokoro`/`Piper`) + optional ROCm benchmark# AGENTS.md — `assistant-agent`

## 1. Mission & Target Host
`assistant-agent` is a self-contained, local-first AI agent daemon for Fedora Linux and KDE Plasma (Wayland): local `llama.cpp` / `llama-swap` inference -> Core Daemon + deterministic Policy Gatekeeper -> isolated MCP tool servers & native browser subagent -> local Web UI and desktop clients.

- **Hardware:** HP EliteBook 845 14" G11 · AMD Ryzen 7 8840HS (Zen 4) + Radeon 780M (RDNA3) · 32 GiB unified RAM (~30.6 GiB usable)
- **OS & Desktop:** Fedora Linux 45 (`x86_64`), SELinux enforcing, `dnf5`, `systemd --user`, rootless Podman, KDE Plasma 6.8+ on **Wayland** (PipeWire, D-Bus, Polkit)

---

## 2. Hard Invariants (NEVER VIOLATE)

1. **Local-First & Explicit Outbound Boundaries:**
   - Default LLM inference runs locally on loopback. If local inference is down or unreachable, fail loudly—NEVER add silent or hidden cloud fallbacks.
   - Outbound network access is permitted ONLY inside explicit, auditable, user-configured connectors and tools, honoring DLP/SSRF guards and full audit logging.
   - Prefer explicit configuration over hidden auto-bootstrapping or silent fallback logic.

2. **Wayland, PipeWire & SELinux Native Only:**
   - NEVER introduce X11-only tools or assumptions (`xdotool`, `xclip`, `xsel`, `DISPLAY`, `xrandr`, X11 keygrabs).
   - Use Wayland/Fedora native interfaces (KDE D-Bus, `wl-clipboard`, XDG Desktop Portals, PipeWire) and respect SELinux enforcing mode (e.g., proper volume relabeling on rootless Podman mounts; never suggest disabling SELinux).

3. **Deterministic Policy Gatekeeper & Browser Governance:**
   - Every tool call MUST pass through deterministic daemon policy logic before execution; the LLM never self-polices.
   - Preserve tiered approvals: **Tier 0** (read-only auto-run), **Tier 1** (local writes / state changes / sensitive browser actions with preview and user approval), and **Tier 2** (privileged / destructive actions requiring user approval + `pkexec` via KDE Polkit; NEVER configure passwordless `sudo`, cache passwords, or use `sudo -S`).
   - Enforce browser domain governance across both navigation and redirects: blocklisted domains fail immediately, unknown domains pause for explicit 3-choice user approval (`allow_once`, `always_allow`, `block`), and allowlisted domains honor configurable sensitive-action guardrails (uploads, downloads, auth/checkout submits).
   - Persist tool calls, policy tiers, approval outcomes, and results to the SQLite audit log.

4. **Unified Browser Stack & Focus Hygiene:**
   - Route agentic browsing and web-LLM browser access through the project's single local `agent-browser` wrapper driving the system Google Chrome binary. Do not introduce duplicate browser engines, redundant Chromium downloads, or brittle site-specific CSS/regex scrapers.
   - Use isolated persistent browser profiles by default; only attach to the user's running browser when explicitly enabled.
   - Never steal KDE Wayland window focus during background browsing unless explicitly requested or during a human takeover/CAPTCHA handoff.

5. **Loopback Binding, Credentials Protection & Repo Hygiene:**
   - Bind inference, daemon HTTP/WebSocket, and local search services strictly to `127.0.0.1` or local Unix sockets—NEVER bind to `0.0.0.0`.
   - **`runtime/credentials/` is sacred:** NEVER modify, overwrite, delete, or log secrets inside `runtime/credentials/`. All credential files must retain `0600` permissions (`0700` directory) and unchanged timestamps; tests and probes must always use isolated temporary copies.
   - Write persistent JSON/config state atomically (temp file + atomic replace) so interrupted runs never leave corrupted files.
   - Enforce explicit directory allowlists and resolve symlinks before file access.
   - Keep ignored local runtime/model/build directories (`llama.cpp/`, `models/`, `bin/`, `runtime/`) strictly untracked—NEVER force-add anything inside them.

6. **Memory Discipline & Zero-Stale-Code Hygiene:**
   - Keep active local AI memory lean (~10–12 GiB); reuse the already-loaded local model for subagents rather than loading extra models, and rely on idle unload / idle browser close.
   - Whenever replacing or retiring a component, route, schema, or dependency, remove all dead code, unused types, obsolete tests, and stale references in the same change and verify with a repo-wide search.

---

## 3. Agent Workflow

### Step 1 — Scope Lock & Root-Cause First (Before Any Edit)
- Inspect the relevant files, configs, logs, or live runtime state first—never guess CLI flags, API schemas, DOM structure, or bug root causes.
- State the active task and the exact files you plan to create or modify.
- Modify ONLY files required for the current task. Do not reformat unrelated files or scaffold speculative future abstractions.
- Snapshot `runtime/credentials/` permissions and timestamps before running tests or live checks.

### Step 2 — Stage 1: Implement & Verify Hermetically
- Implement clean, root-cause fixes—never mask broken behavior by swallowing exceptions or layering brittle regex workarounds.
- Discover and run all relevant verification checks defined by each touched package's config (linter, formatter check, static typecheck, unit/component test suite, production build, and shell-script checks).
- Keep all automated unit and component tests 100% hermetic—never launch real browsers, rely on live external websites, or mutate `runtime/` during automated test runs.
- If code or routes were replaced or removed, run a repo-wide search to confirm zero stale references remain.

### Step 3 — Host & Service Approval Gate
- Propose short, single-purpose commands for host-level actions rather than chained mega-one-liners.
- NEVER silently restart/enable `systemd` units, run `sudo dnf`, edit `/etc`, or overwrite `~/.config`. Present the exact command and wait for explicit user approval first.

### Step 4 — Stage 2: Live Verification & Cleanup (When Applicable)
- After receiving approval for any service restart, verify daemon health, freshly served frontend assets (when web code changed), and the live end-to-end user path—exercising the real Web UI and connectors rather than only direct Python scripts—with zero console errors, uncaught page errors, or unexpected HTTP `4xx`/`5xx` failures.
- Clean up every temporary chat session, test policy/history entry, scratch script/file, temporary loopback server, and background browser process so default state is restored and zero stray browser processes remain.

### Step 5 — Mandatory Verification & Hygiene Report
Report verbatim output for:
1. All checks run across touched packages (plus any dead-code search results).
2. Confirmation that `runtime/credentials/` permissions (`0600`) and timestamps are unchanged.
3. Git status and diff summary confirming zero unrelated edits and zero untracked ignored artifacts.

---

## 4. Stop Rules
- If any verification check fails twice with the same root cause, **STOP**. Report exact stderr and root cause—never weaken assertions, skip checks, or bypass policy/safety rules.
- **NEVER run `git commit` or `git push`** unless explicitly instructed by the user.
- **Stop after verification and wait for user review/commit** before moving to the next task.