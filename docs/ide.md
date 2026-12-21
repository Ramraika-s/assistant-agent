# Assistant IDE (`bin/assistant-ide`) — Operator Manual

This guide covers the local, Wayland-native VSCodium runtime, deterministic `assistant-ide-agent` extension installer, safe update workflows, targeted recovery procedures, security boundaries, and troubleshooting.

---

## 1. Directory & Data Map

| Path | Tracked in Git? | Purpose |
| --- | --- | --- |
| `scripts/install_ide.py` | Yes | SHA-256 verified VSCodium installer/updater, deterministic local `.vsix` packager, starter-pack installer, first-launch config seeder, KDE `.desktop` manager |
| `bin/assistant-ide` | Yes | Wayland-native launcher wrapping `./vscode/bin/codium` with isolated dirs and `ASSISTANT_IPC_SOCK` |
| `clients/vscode-extension/` | Yes | TypeScript extension host + Vite webview source (`assistant-local.assistant-ide-agent`) |
| `packages/agent-ui/` | Yes | Shared React UI package consumed by both the Web UI and the IDE webview |
| `./vscode/` | No (gitignored) | Prebuilt Linux x64 VSCodium binary bundle (atomically swapped on updates) |
| `runtime/vscode-data/` | No (gitignored, `0700`) | Isolated IDE user data (`argv.json`, `User/settings.json`, UI state) — protected in `scripts/maintain_runtime.py` |
| `runtime/vscode-extensions/` | No (gitignored, `0700`) | Isolated Open VSX starter pack, local `assistant-ide-agent`, and user-installed extensions — protected in `scripts/maintain_runtime.py` |
| `runtime/checkpoints/` | No (gitignored, `0700`) | Hash-verified pre-turn file snapshots for `auto_apply_edits=true` — protected in `scripts/maintain_runtime.py` |
| `runtime/ipc/assistant-agent.sock` | No (gitignored, `0600`) | Local Unix Domain Socket used by the IDE extension (authenticated via kernel `SO_PEERCRED`) |

### Sacred Directories (NEVER Touched by IDE Scripts)

- **`runtime/credentials/`** (`0700` dir / `0600` files) — API keys, OAuth tokens, and provider secrets. Never read, modified, deleted, or copied by `scripts/install_ide.py` or `bin/assistant-ide`.
- **`runtime/assistant_agent.db`** — Core chat history, audit log, and policy database. Managed strictly by the daemon and `scripts/maintain_runtime.py`.

> **Portable Mode Trap Warning:** NEVER create a `./vscode/data/` directory inside `./vscode/`. VS Code / VSCodium treats `data/` next to the binary as Portable Mode and silently ignores `--user-data-dir` and `--extensions-dir`. Both `scripts/install_ide.py` and `bin/assistant-ide` refuse to run if `./vscode/data/` exists.

---

## 2. First-Time Install & Launch

### Install VSCodium, Starter Pack, Local Extension & KDE Entry

```bash
python3 scripts/install_ide.py --install-desktop
```

What this does (without touching `runtime/credentials/` or `runtime/assistant_agent.db`):

1. Resolves the latest Linux x64 `VSCodium-linux-x64-*.tar.gz` release from `VSCodium/vscodium` and its official `.sha256` checksum.
2. Verifies the SHA-256 checksum strictly (aborts without modifying `./vscode/` on mismatch), checks no `data/` directory exists inside the extracted bundle, and atomically swaps into `./vscode/`.
3. Creates `runtime/vscode-data/` and `runtime/vscode-extensions/` with mode `0700` and seeds `argv.json` and `User/settings.json` only if missing.
4. Installs missing extensions from the audited zero-telemetry Open VSX starter pack:
   - `PKief.material-icon-theme`
   - `charliermarsh.ruff`
   - `astral-sh.ty`
   - `rust-lang.rust-analyzer`
   - `dbaeumer.vscode-eslint`
   - `esbenp.prettier-vscode`
5. Runs `pnpm --dir packages/agent-ui typecheck` and `pnpm --dir clients/vscode-extension build`, packages a deterministic local `.vsix` (no `node_modules`), and installs `assistant-local.assistant-ide-agent` with `--force`.
6. Writes `~/.local/share/applications/assistant-ide.desktop` and runs `update-desktop-database` when available.

### Launch

From any directory:

```bash
./bin/assistant-ide
./bin/assistant-ide /path/to/project
```

From KDE Plasma: open **KRunner** (`Alt+Space`) or the **Application Launcher** and search for **Assistant IDE**.

### Preview Without Mutating Disk

```bash
python3 scripts/install_ide.py --dry-run
```

---

## 3. Safe Updates (Zero Breakage)

Each operation is single-purpose so updating one layer never breaks or resets another:

| Task | Command |
| --- | --- |
| Update VSCodium to latest Linux x64 release | `python3 scripts/install_ide.py --update-ide` |
| Pin or roll back VSCodium to a specific tag | `python3 scripts/install_ide.py --update-ide --version <tag>` |
| Rebuild & reinstall only `assistant-ide-agent` | `python3 scripts/install_ide.py --rebuild-extension` |
| Install any missing starter-pack extensions | `python3 scripts/install_ide.py --install-starter-pack` |
| List installed extensions with versions | `python3 scripts/install_ide.py --list-extensions` |
| Re-seed missing config files only | `python3 scripts/install_ide.py --seed-config` |

**Preservation guarantees:**

- Existing `runtime/vscode-data/User/settings.json` and `runtime/vscode-data/argv.json` are **never overwritten** unless you explicitly pass `--reset-settings`.
- `--install-starter-pack` checks `--list-extensions` first and installs **only missing IDs**. Manually installed user extensions in `runtime/vscode-extensions/` are never uninstalled or modified.
- `--rebuild-extension` replaces strictly `assistant-local.assistant-ide-agent` via `--force`.
- `--update-ide` downloads and verifies into a temporary sibling directory before performing an atomic rename swap; if checksum verification or extraction fails, the existing `./vscode/` installation remains untouched.

---

## 4. Safe Reset & Recovery Procedures

> **Never run `rm -rf runtime/`.** That would destroy `runtime/credentials/`, `runtime/assistant_agent.db`, backups, browser profiles, and IDE state.

### Re-seed Default IDE Settings (With Automatic Backup)

```bash
python3 scripts/install_ide.py --reset-settings
```

Creates a timestamped backup (`runtime/vscode-data/User/settings.json.bak.<UTC-timestamp>`) before writing fresh defaults.

### Clear Stale Turn Checkpoints

Only when you are sure you no longer need rollback snapshots for `auto_apply_edits=true` turns:

```bash
ls -la runtime/checkpoints/
# Remove a specific session directory rather than all of runtime/:
rm -rf runtime/checkpoints/<session_id>
```

### Remove the KDE Desktop Entry

```bash
python3 scripts/install_ide.py --uninstall-desktop
```

### Roll Back VSCodium

```bash
python3 scripts/install_ide.py --update-ide --version <previous-tag>
```

---

## 5. Security, Trust & Permissions Model

- **Kernel `SO_PEERCRED` UDS Auth:** The IDE extension connects to `runtime/ipc/assistant-agent.sock` (`0600` socket inside `0700` `runtime/ipc/`). The daemon authenticates the caller via kernel UID (`SO_PEERCRED`). The extension never reads `runtime/daemon.token` or any file in `runtime/credentials/`.
- **Minimal Proposed API Scope:** `--enable-proposed-api assistant-local.assistant-ide-agent` (also recorded in `runtime/vscode-data/argv.json`) is scoped strictly to our local extension ID (enabling VS Code APIs such as `scm/inputBox` integration).
- **Telemetry Disabled:** Default `argv.json` sets `"enable-crash-reporter": false`, and default `settings.json` sets `"telemetry.telemetryLevel": "off"`, `"extensions.autoUpdate": false`, and `"extensions.autoCheckUpdates": false`.
- **Workspace Scope & Permission Modes:** Sessions carry an explicit `workspace_path` (validated against the immutable Protected Blocklist, including symlink resolution), recursive folder+subfolders scope, and a `permission_mode` of:
  - `request_review` (default): previews and prompts before edits/commands.
  - `auto`: allows nested writes and safe/test commands inside approved folder scope; prompts on destructive commands or external writes.
  - `turbo`: auto-approves inside approved folder scope while unconditionally enforcing:
    - rootless `bwrap` sandboxing (`_require_sandbox=True`),
    - immutable Protected Blocklist,
    - `sudo` deny,
    - Tier 2 `pkexec` via KDE Polkit,
    - Tier 3 Send PIN, and
    - Tier 4 forbidden operations.
- **No Secret Exposure & Watch Hygiene:** Default `files.watcherExclude` and `search.exclude` ignore `**/vscode/**` and `**/runtime/**` so opening `assistant-agent` itself does not exhaust inotify watches or index runtime state.

---

## 6. Troubleshooting

### Verify Daemon IPC Socket

```bash
ls -la runtime/ipc/assistant-agent.sock
```

Expected: Unix socket (`s`), mode `srw-------` (`0600`), owned by your user. If missing, check `systemctl --user status assistant-agent-daemon.service`.

### Verify No Portable-Mode Trap Exists

```bash
test ! -e vscode/data && test ! -L vscode/data && echo "OK: no portable data trap"
```

### Verify Wayland Flags & Runtime Mode

`bin/assistant-ide` passes:

- `--ozone-platform-hint=auto`
- `--enable-features=UseOzonePlatform,WaylandWindowDecorations`
- `--user-data-dir <repo>/runtime/vscode-data`
- `--extensions-dir <repo>/runtime/vscode-extensions`
- `--enable-proposed-api assistant-local.assistant-ide-agent`

Confirm directory permissions:

```bash
stat -c '%a %n' runtime/vscode-data runtime/vscode-extensions
```

Expected: `700` for both.

### Inspect Extension Host Logs

Inside VSCodium: open **Command Palette** (`Ctrl+Shift+P`) → **Developer: Open Extension Logs Folder**, or inspect the latest session folder under:

```bash
ls -lt runtime/vscode-data/logs/ | head -n 10
```

### Check Nested Git Repositories & `terminal.integrated.defaultProfile.linux`

- Default settings enable `"git.autoRepositoryDetection": "subFolders"` so nested repositories (such as `llama.cpp`) are visible until disabled.
- Default shell profile is `"zsh"` when `zsh` is found on `PATH`, falling back to `"bash"` otherwise.

---

## 7. Verified Baseline (Task 16B.1)

Verified on Fedora Linux `x86_64` (no `./vscode/data/` portable trap, `0700` dirs / `0600` configs):

- **VSCodium:** `1.143.17232` (`VSCodium-linux-x64-1.143.17232.tar.gz`, commit `c072cf642cbbadabefa22f39c58cc902a8b7427f`)
- **SHA-256:** `ca1895aa040bd91a09c709d79eac7862d8c1aa0237fdc25b503deeb8bcd87efd`
- **Installed extensions:**
  - `assistant-local.assistant-ide-agent@0.1.0`
  - `astral-sh.ty@2026.136.0`
  - `charliermarsh.ruff@2026.102.0`
  - `dbaeumer.vscode-eslint@3.0.34`
  - `esbenp.prettier-vscode@12.4.0`
  - `pkief.material-icon-theme@5.41.0`
  - `rust-lang.rust-analyzer@0.3.3113`
- **Desktop entry note:** `--install-desktop` writes to `$XDG_DATA_HOME/applications/assistant-ide.desktop` (defaulting to `~/.local/share/applications/assistant-ide.desktop`). If you run it inside an alternate profile environment, re-run `python3 scripts/install_ide.py --install-desktop` from your main desktop shell so KRunner indexes it.
