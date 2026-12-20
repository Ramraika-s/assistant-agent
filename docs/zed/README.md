# Zed Export Workspace (Offline / Local-ACP Distribution)

> Status: **VERIFIED & READY FOR MANUAL PROMOTION (`VERIFIED.sha256` written and passed `sha256sum -c`).**
> Stripped release binaries (`3.0M` CLI, `326M` editor) built with `mold`, `RELEASE_VERSION=1.33.0`, and `ZED_UPDATE_EXPLANATION="Managed locally in assistant-agent/zed"`.
> **All Gates A, B, C (7/7 CLI flags), D1 (`0` `AF_INET`/`AF_INET6`/DNS syscalls), D2 (ACP Unix-socket bridge), D3 (AMD Radeon 780M RADV hardware Vulkan, `is_software_emulated: false`), and E PASS.** See [fork-ledger.md](file:///home/shivam/Desktop/zed/_assistant_export/docs/fork-ledger.md) Section 11.

## Architecture
- **Source fork & patch workspace:** `/home/shivam/Desktop/zed` (`origin`: `https://github.com/Ramraika-s/zed.git`, **no `upstream` remote**)
  - Branch: `local-hardened-v1.33.0` (3 minimal Option A patches replayed onto pristine `v1.33.0`)
  - Excluded export directory: `/home/shivam/Desktop/zed/_assistant_export/` (via `.git/info/exclude`)
- **Runtime destination (managed manually):** `/home/shivam/Desktop/assistant-agent/zed/`
  - `bin/zed` (from `_assistant_export/dist/bin/zed`)
  - `libexec/zed-editor` (from `_assistant_export/dist/libexec/zed-editor`)
  - `settings.json` template (from `_assistant_export/config/zed/settings.json`)

## Layout
```text
_assistant_export/
├── build-reports/
│   ├── cargo-audit.json     # Full cargo-audit JSON report
│   └── egress-audit.log     # Rootless bwrap --unshare-net strace report
├── config/zed/
│   └── settings.json        # Verified v1.33.0 offline / local-ACP template
├── dist/
│   ├── bin/zed              # Stripped CLI binary (3.0M)
│   ├── libexec/zed-editor   # Stripped editor binary (326M)
│   ├── MANIFEST.json        # Reproducibility metadata & SHA-256 checksums
│   └── VERIFIED.sha256      # Written only when all verify-zed.sh gates pass
├── docs/
│   ├── fork-ledger.md       # Source audit, patch checksums, cargo-audit, build & verify metadata
│   └── zed/
│       ├── README.md        # This file
│       └── patches/         # Per-patch rebase notes
├── patches/zed/             # Exported git format-patch series (0001..0005)
└── scripts/
    ├── sync-and-build.sh    # Reproducible patch replay, audit, build, strip & stage
    └── verify-zed.sh        # Rootless binary, XDG-isolation, CLI-flag & egress audit
```

## Patch Series Index
| # | File | Purpose |
|---|---|---|
| 0001 | `0001-Suppress-telemetry-and-crash-reporting.patch` | Suppress `/telemetry/events`, crash handler, minidump & hang uploads |
| 0002 | `0002-Hide-sign-in-and-cloud-upsells.patch` | Hide sign-in/banners/user menu & skip first-launch cloud onboarding |
| 0003 | `0003-Disable-cloud-predictions-autoupdate-and-silent-down.patch` | Default predictions to `none`, disable auto-update & silent extension checks |
| 0004 | `0004-Disable-eager-localhost-model-provider-probes.patch` | Disable eager localhost model probes in `ollama`, `lmstudio`, `llama_cpp`, and `agent.rs` |
| 0005 | `0005-Disable-startup-remote-ACP-registry-fetch.patch` | Disable startup fetch of `cdn.agentclientprotocol.com` in `agent_registry_store.rs` |

## Syncing & Rebuilding for a Future Stable Tag (`vX.Y.Z`)
1. Sync your fork on GitHub (or fast-forward tags to `origin` — do **not** add an `upstream` remote):
   ```bash
   cd /home/shivam/Desktop/zed
   git fetch origin --tags --force
   git push origin "refs/tags/vX.Y.Z:refs/tags/vX.Y.Z"   # only if mirroring locally-fetched tag
   ```
2. Replay patches, audit, build, strip, and stage:
   ```bash
   ./_assistant_export/scripts/sync-and-build.sh --tag vX.Y.Z
   ```
   Optional flags: `--fetch`, `--linker <auto|mold|lld|default>`, `--jobs <N>` (default `12`), `--strict-audit`.

## Running Verification
```bash
cd /home/shivam/Desktop/zed
./_assistant_export/scripts/verify-zed.sh
```
To verify a promoted runtime copy later:
```bash
./_assistant_export/scripts/verify-zed.sh --root /home/shivam/Desktop/assistant-agent/zed
```

## Manual LKG Backup & Promotion Commands (Do Not Auto-Run Before `VERIFIED.sha256` Exists)
```bash
TS="$(date -u +%Y%m%dT%H%M%SZ)"
DEST="/home/shivam/Desktop/assistant-agent/zed"
SRC="/home/shivam/Desktop/zed/_assistant_export"

# 1. Back up current LKG (if present)
mkdir -p "${DEST}/backup/${TS}" "${DEST}/bin" "${DEST}/libexec" "${DEST}/docs"
[[ -f "${DEST}/bin/zed" ]] && cp -a "${DEST}/bin/zed" "${DEST}/backup/${TS}/zed"
[[ -f "${DEST}/libexec/zed-editor" ]] && cp -a "${DEST}/libexec/zed-editor" "${DEST}/backup/${TS}/zed-editor"
[[ -f "${DEST}/MANIFEST.json" ]] && cp -a "${DEST}/MANIFEST.json" "${DEST}/backup/${TS}/MANIFEST.json"

# 2. Promote verified binaries, metadata, docs, and settings template
install -m 755 "${SRC}/dist/bin/zed" "${DEST}/bin/zed"
install -m 755 "${SRC}/dist/libexec/zed-editor" "${DEST}/libexec/zed-editor"
cp -f "${SRC}/dist/MANIFEST.json" "${DEST}/MANIFEST.json"
[[ -f "${SRC}/dist/VERIFIED.sha256" ]] && cp -f "${SRC}/dist/VERIFIED.sha256" "${DEST}/VERIFIED.sha256"
cp -f "${SRC}/docs/fork-ledger.md" "${DEST}/docs/fork-ledger.md"
cp -a "${SRC}/docs/zed" "${DEST}/docs/"
cp -f "${SRC}/config/zed/settings.json" "${DEST}/settings.json.template"
```

## `assistant-agent` Handoff Checklist
- Mount `/home/shivam/Desktop/assistant-agent/runtime/acp/` read-write so `assistant-acp` can reach `runtime/acp/assistant-acp.sock` inside `bwrap --unshare-net`.
- Export **all four** XDG env vars alongside `--user-data-dir <dir>` in the launcher wrapper (Phase 4 empirically confirmed `--user-data-dir` alone still creates `$HOME/.cache/zed`):
  - `XDG_CONFIG_HOME=<dir>/xdg-config`
  - `XDG_DATA_HOME=<dir>/xdg-data`
  - `XDG_CACHE_HOME=<dir>/xdg-cache`
  - `XDG_STATE_HOME=<dir>/xdg-state`
  - Place `settings.json` at `<dir>/config/settings.json` (remember `--user-data-dir <dir>` maps `config_dir()` to `<dir>/config`, **not** `<dir>/zed`).
- **Unset `DISPLAY`** (and `DBUS_SESSION_BUS_ADDRESS` if not needed) inside the `bwrap` sandbox so Zed uses pure Wayland without attempting X11 `:6000` TCP fallback or inheriting the parent session DBus socket.
- **Mount GPU & PCI metadata for Radeon 780M hardware Vulkan (`RADV`):**
  - `--dev-bind /dev/dri /dev/dri`
  - `--ro-bind /sys/dev/char /sys/dev/char`
  - `--ro-bind /sys/devices /sys/devices`
  - `--ro-bind-try /sys/bus/pci /sys/bus/pci`
  *(Without those `/sys` mounts, Mesa RADV cannot enumerate the Radeon 780M and Zed falls back to software `llvmpipe`.)*
- Export `ZED_UPDATE_EXPLANATION="Managed locally in assistant-agent/zed"` in the wrapper environment as defense-in-depth.
- Enforce workspace trust, write locks, secret masking, and download locks in the `assistant-agent` launcher wrapper.
- Keep `"disable_ai"` omitted or `false` so Agent Panel and `"type": "custom"` ACP servers stay enabled.
- Maintain a headless CLI `--diff` fallback in `assistant-agent` if Wayland is unavailable.

## Rollback
Restore the previous Last-Known-Good (LKG) snapshot:
```bash
DEST="/home/shivam/Desktop/assistant-agent/zed"
BACKUP="${DEST}/backup/<timestamp>"
install -m 755 "${BACKUP}/zed" "${DEST}/bin/zed"
install -m 755 "${BACKUP}/zed-editor" "${DEST}/libexec/zed-editor"
cp -f "${BACKUP}/MANIFEST.json" "${DEST}/MANIFEST.json"
```
