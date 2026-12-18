# Custom Zed Fork Workflow (`assistant-agent`)

This document describes the two-folder build and deployment workflow for the custom Zed editor used by `assistant-agent`.

## Two-Folder Architecture

| Folder | Purpose | Git Status |
| --- | --- | --- |
| `/home/shivam/Desktop/zed` | Upstream Zed clone, custom patches, and Cargo build tree | Separate repository |
| `/home/shivam/Desktop/assistant-agent/zed/` | Deployed release binaries only (`./zed/bin/zed`, `./zed/libexec/zed-editor`) | Strictly gitignored |

Do **not** add Zed build scripts or LSP installer scripts inside `assistant-agent`. Build Zed inside `/home/shivam/Desktop/zed` and copy the compiled artifacts manually into `./zed/`.

## Manual Copy & Deployment

After building Zed in `/home/shivam/Desktop/zed`:

1. Ensure destination directories exist:
   ```bash
   mkdir -p /home/shivam/Desktop/assistant-agent/zed/bin
   mkdir -p /home/shivam/Desktop/assistant-agent/zed/libexec
   ```
2. Copy the compiled CLI launcher and editor binary into `./zed/`:
   - `/home/shivam/Desktop/assistant-agent/zed/bin/zed`
   - `/home/shivam/Desktop/assistant-agent/zed/libexec/zed-editor`
3. Record the pinned upstream tag/SHA, build date, and SHA-256 checksums of both binaries in [fork-ledger.md](fork-ledger.md).

## Isolated Runtime & Update Suppression

Always launch the deployed editor with isolated data storage and auto-update disabled so host `~/.config/zed` is never touched:

- **User data directory:** `--user-data-dir /home/shivam/Desktop/assistant-agent/runtime/zed-data`
- **Settings file:** `runtime/zed-data/config/settings.json` (synced via `ZedConfigSync` Enforced-Key Merge from tracked [config/zed/settings.json](../../config/zed/settings.json))
- **Update suppression:** Export `ZED_UPDATE_EXPLANATION="Managed manually via docs/zed/README.md (two-folder local build)"` when launching Zed.

## Smoke Verification Checks

Before using a newly copied Zed build:

1. Verify binaries exist and are executable:
   ```bash
   ls -la zed/bin/zed zed/libexec/zed-editor
   ```
2. Record SHA-256 checksums:
   ```bash
   sha256sum zed/bin/zed zed/libexec/zed-editor
   ```
3. Run the daemon diagnostic check (`CodingDoctor`) to verify binary presence, `fs.inotify.max_user_watches`, `runtime/acp/` (`0700`), and `runtime/zed-data/config/settings.json` sync status.
4. Confirm telemetry (`diagnostics`, `metrics`), edit prediction (`none`), `trust_all_worktrees` (`false`), and extension auto-install/update locks remain enforced in `runtime/zed-data/config/settings.json`.
5. Confirm `git status --short` shows zero untracked files under `zed/` or `runtime/`.
