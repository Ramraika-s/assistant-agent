# Operator Runbook — `assistant-agent`

Copy-pasteable procedures for operating, auditing, backing up, and troubleshooting the local `assistant-agent` stack on Fedora Linux 45 / KDE Plasma 6 (Wayland). Run all commands from the repository root unless noted.

---

## 1. Service Management (`systemd --user`)

The stack consists of 5 `systemd --user` units:
- `assistant-agent-llm.service` (`llama-swap` on `127.0.0.1:8080`)
- `assistant-agent-searxng.service` (rootless Podman SearXNG on `127.0.0.1:8888`)
- `assistant-agent-daemon.service` (FastAPI/WS daemon + Web UI on `127.0.0.1:8787`)
- `assistant-agent-krunner.service` (KRunner D-Bus `org.assistantagent.KRunner`)
- `assistant-agent-tray.service` (KDE StatusNotifier + notifications `org.assistantagent.Tray`)

Check all service states:
```bash
systemctl --user status \
  assistant-agent-llm.service \
  assistant-agent-searxng.service \
  assistant-agent-daemon.service \
  assistant-agent-krunner.service \
  assistant-agent-tray.service --no-pager
```

Restart the daemon (e.g., after code or config changes):
```bash
systemctl --user restart assistant-agent-daemon.service
```

Restart KDE client services:
```bash
systemctl --user restart assistant-agent-krunner.service assistant-agent-tray.service
```

Inspect recent logs for a service:
```bash
journalctl --user -u assistant-agent-daemon.service -n 80 --no-pager
```

Verify loopback-only listeners (must only show `127.0.0.1` or `::1`, never `0.0.0.0`):
```bash
ss -tlnp | grep -E ':(8080|8787|8888)\b'
```

---

## 2. Health Checks, Coding Diagnostics & Audits

Single-command read-only stack diagnostic:
```bash
python3 scripts/doctor.py
```

Machine-readable JSON output:
```bash
python3 scripts/doctor.py --json
```

Coding & isolated Zed diagnostics (requires daemon bearer token; verifies `assistant_acp` + `acp_socket` `0600` connectable):
```bash
TOKEN="$(cat runtime/daemon.token)"
curl -sS -H "Authorization: Bearer ${TOKEN}" http://127.0.0.1:8787/coding/doctor
ls -la runtime/acp/ runtime/acp/assistant-acp.sock
```

### Isolated Zed Workflow & Launcher Verification

Compiled Zed binaries are built in `/home/shivam/Desktop/zed` and copied into gitignored `./zed/bin/zed` and `./zed/libexec/zed-editor` (see [docs/zed/README.md](zed/README.md)).

```bash
# Sync enforced security/privacy/ACP keys into runtime/zed-data/config/settings.json
TOKEN="$(cat runtime/daemon.token)"
curl -sS -X POST -H "Authorization: Bearer ${TOKEN}" http://127.0.0.1:8787/coding/zed/sync

# Print the exact rootless bwrap argv without launching GUI Zed
./bin/zed --print-bwrap-cmd

# Verify Zed runs cleanly inside bwrap --unshare-net without touching ~/.config/zed
./bin/zed --version
```

Full-stack live audit (services, loopback sockets, auth `401`/`403`, core MCPs & browser service, Tier 0/1 policy gates, Vision, KDE D-Bus):
```bash
python3 scripts/verify_full_stack_audit.py
```

Runtime disk/DB/backup status:
```bash
python3 scripts/maintain_runtime.py status
```

Dry-run cleanup of old screenshots, browser artifacts, and discarded workspaces (add `--apply` to delete):
```bash
python3 scripts/maintain_runtime.py cleanup --days 7
```

---

## 3. Online SQLite Backup, Verification & Safe Restore

`scripts/maintain_runtime.py` uses SQLite `VACUUM INTO` for safe online backups of `runtime/assistant_agent.db` and `runtime/files_rag.db` into `runtime/backups/backup_<YYYYMMDD_HHMMSSZ>/` with `0700` directory and `0600` file permissions.

Create and verify a backup:
```bash
python3 scripts/maintain_runtime.py backup --keep 7
python3 scripts/maintain_runtime.py verify
```

### Safe Restore Procedure
Never overwrite a live WAL-mode SQLite database while the daemon is running.

1. Stop the daemon so no process holds open handles or WAL locks:
   ```bash
   systemctl --user stop assistant-agent-daemon.service
   ```
2. Verify the target backup before restoring:
   ```bash
   BACKUP_DIR="runtime/backups/backup_YYYYMMDD_HHMMSSZ"
   python3 scripts/maintain_runtime.py verify --backup-dir "$BACKUP_DIR"
   ```
3. Remove stale `-wal` and `-shm` files and copy the verified database back:
   ```bash
   rm -f runtime/assistant_agent.db-wal runtime/assistant_agent.db-shm
   cp "$BACKUP_DIR/assistant_agent.db" runtime/assistant_agent.db
   chmod 600 runtime/assistant_agent.db
   ```
   *(If restoring `files_rag.db` as well, repeat the `rm -f` / `cp` / `chmod 600` steps for `runtime/files_rag.db`.)*
4. Run an integrity check on the restored database:
   ```bash
   python3 -c 'import sqlite3; c=sqlite3.connect("runtime/assistant_agent.db"); print(c.execute("PRAGMA integrity_check;").fetchall()); c.close()'
   ```
5. Start the daemon again and verify health:
   ```bash
   systemctl --user start assistant-agent-daemon.service
   python3 scripts/doctor.py
   ```

---

## 4. Bearer Token Rotation

The daemon authenticates HTTP/WebSocket clients using `runtime/daemon.token` (`0600`).

1. Stop the daemon and KDE clients:
   ```bash
   systemctl --user stop assistant-agent-krunner.service assistant-agent-tray.service assistant-agent-daemon.service
   ```
2. Remove the old token (the daemon will generate a fresh 32-byte `secrets.token_urlsafe(32)` token with `0600` permissions on startup):
   ```bash
   rm -f runtime/daemon.token
   ```
3. Start the daemon, verify permissions, then restart KRunner and Tray so they pick up the new token:
   ```bash
   systemctl --user start assistant-agent-daemon.service
   stat -c "%a %n" runtime/daemon.token
   systemctl --user start assistant-agent-krunner.service assistant-agent-tray.service
   ```
4. Reload any open browser tab at `http://127.0.0.1:8787/` so the injected `<meta name="assistant-token">` tag refreshes.

---

## 5. Troubleshooting Playbook

- **`HTTP 503` / `LocalLLMUnavailableError`:**
  Check `systemctl --user status assistant-agent-llm.service` and `curl -sS http://127.0.0.1:8080/v1/models`. Inspect `journalctl --user -u assistant-agent-llm.service -n 50 --no-pager`.
- **`web_search` fails or SearXNG unreachable:**
  Check `systemctl --user status assistant-agent-searxng.service` and `curl -sS "http://127.0.0.1:8888/search?q=fedora&format=json" | head -c 200`. Ensure `runtime/searxng` retains SELinux `:Z` labeling.
- **Browser (`agent-browser` / `@web_llm`) fails to launch or Wayland error:**
  Verify `WAYLAND_DISPLAY` is active in the user systemd environment (`systemctl --user show-environment | grep WAYLAND_DISPLAY`), `runtime/tools/agent-browser` is executable, and `/usr/bin/google-chrome-stable` exists. Run **Run Browser Doctor** in the **Browser** Web UI view (`POST /browser/doctor`) to verify binary, Chrome, live snapshot, and zero stray PIDs.
- **HTTP `401 Unauthorized` or `403 Forbidden`:**
  Ensure requests target `127.0.0.1:8787` or `localhost:8787` (non-loopback `Host`/`Origin` headers return `403`) and include `Authorization: Bearer $(cat runtime/daemon.token)`.
- **Tier 2 `pkexec` fails:**
  Confirm `infra/systemd/assistant-agent-daemon.service` has `NoNewPrivileges=no` and an active KDE Polkit authentication agent is running in the graphical session.

---

## 6. Running Test Suites

Run lint, formatting, and unit tests for each component:

```bash
# Rust Crates (assistant-policy, assistant-code, assistant-acp)
cd crates && cargo fmt --check && cargo clippy --workspace --all-targets -- -D warnings && cargo test --workspace

# Core Daemon
cd daemon && .venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/pytest -v

# MCP Servers
cd mcp_servers/fedora_sys && .venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/pytest -v
cd mcp_servers/dev_ops && .venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/pytest -v
cd mcp_servers/web_search && .venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/pytest -v
cd mcp_servers/files_rag && .venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/pytest -v
cd mcp_servers/kde_wayland && .venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/pytest -v

# KDE Clients
cd clients/kde_krunner && .venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/pytest -v
cd clients/kde_tray && .venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/pytest -v

# Web UI
cd web && pnpm typecheck && pnpm exec vitest run && pnpm build

# Shell Launcher Check
bash -n infra/zed/zed-launcher.sh
```
