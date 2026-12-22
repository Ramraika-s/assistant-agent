# AGENTS.md — `assistant-agent`

## 1. Mission & Target Host
`assistant-agent` is a self-contained, local-first AI agent daemon for Fedora Linux and KDE Plasma (Wayland): local `llama.cpp` / `llama-swap` inference -> Core Daemon + deterministic Policy Gatekeeper -> isolated MCP tool servers, coding sandbox & native browser subagent -> local Web UI and desktop clients.

- **Hardware:** HP EliteBook 845 14" G11 · AMD Ryzen 7 8840HS (Zen 4) + Radeon 780M (RDNA3) · 32 GiB unified RAM (~30.6 GiB usable)
- **OS & Desktop:** Fedora Linux 45 (`x86_64`), SELinux enforcing, `dnf5`, `systemd --user`, rootless Podman, KDE Plasma 6.8+ on **Wayland** (PipeWire, D-Bus, Polkit)

### Directory Map
- **`prompts/` & `skills/`:** Runtime assistant assets hot-reloaded by `PromptRegistry` (`prompts/{core,modes,workers,namespaces}/*.md`) and `SkillRegistry` (`skills/<slug>/SKILL.md`).
- **`daemon/`, `mcp_servers/`, `crates/assistant-code/`:** Executable runtime code—FastAPI core daemon & built-in tools, Python stdio MCP servers, and the Rust sandboxed coding MCP binary.
- **`web/`, `packages/agent-ui/`, `clients/`:** Local Web UI SPA, shared UI package, VSCodium extension, and KDE Plasma desktop clients.
- **`runtime/` (ignored):** Local SQLite DB, IPC socket, token, uploads, browser profiles, and sacred `runtime/credentials/`.

---

## 2. Hard Invariants (NEVER VIOLATE)

1. **Local-First & Explicit Outbound Boundaries:**
   - Default LLM inference runs locally on loopback. If local inference is down or unreachable, fail loudly—NEVER add silent or hidden cloud fallbacks.
   - Outbound network access is permitted ONLY inside explicit, auditable, user-configured connectors and tools, honoring DLP/SSRF guards and full audit logging.
   - Prefer explicit configuration over hidden auto-bootstrapping or silent fallback logic.

2. **Wayland, PipeWire & SELinux Native Only:**
   - NEVER introduce X11-only tools or assumptions (`xdotool`, `xclip`, `xsel`, `DISPLAY`, `xrandr`, X11 keygrabs).
   - Use Wayland/Fedora native interfaces (KDE D-Bus, `wl-clipboard`, XDG Desktop Portals, PipeWire) and respect SELinux enforcing mode (e.g., proper volume relabeling on rootless Podman mounts; never suggest disabling SELinux).

3. **Deterministic Policy Gatekeeper, Coding Sandbox & Browser Governance:**
   - Every tool call MUST pass through deterministic daemon policy logic before execution; the LLM never self-polices.
   - Preserve tiered approvals: **Tier 0** (read-only auto-run), **Tier 1** (local writes / state changes / sensitive browser actions with preview and user approval), and **Tier 2** (privileged / destructive actions requiring user approval + `pkexec` via KDE Polkit; NEVER configure passwordless `sudo`, cache passwords, or use `sudo -S`).
   - Enforce rootless `bwrap` sandboxing and 4-choice approvals (`allow_once`, `always_allow`, `deny_once`, `block`) for unknown coding commands and out-of-workspace writes.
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
   - Keep ignored local runtime/model/build directories (`llama.cpp/`, `models/`, `bin/`, `vscode/`, `crates/target/`, `runtime/`) strictly untracked—NEVER force-add anything inside them.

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

### Step 4 — Stage 2: Live Verification, Docs Sync & Cleanup (When Applicable)
- After receiving approval for any service restart, verify daemon health, freshly served frontend assets (when web code changed), and the live end-to-end user path—exercising the real Web UI and connectors rather than only direct Python scripts—with zero console errors, uncaught page errors, or unexpected HTTP `4xx`/`5xx` failures.
- Update `docs/phases.md` and any affected documentation to reflect shipped changes.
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