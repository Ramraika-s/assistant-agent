#!/usr/bin/env bash
# Hardened rootless Wayland/Vulkan bwrap --unshare-net launcher for local Zed.
# Self-contained inside assistant-agent; zero sudo, zero X11, zero session DBus leakage.
set -euo pipefail

SCRIPT_PATH="$(readlink -f "${BASH_SOURCE[0]}")"
REPO_ROOT="$(cd "$(dirname "${SCRIPT_PATH}")/../.." && pwd)"

ZED_BIN="${REPO_ROOT}/zed/bin/zed"
ZED_DATA_DIR="${REPO_ROOT}/runtime/zed-data"
ACP_DIR="${REPO_ROOT}/runtime/acp"
STAGING_DIR="${REPO_ROOT}/runtime/staging"
POLICY_FILE="${REPO_ROOT}/runtime/coding_policy.json"
CREDS_DIR="${REPO_ROOT}/runtime/credentials"

PRINT_CMD=0
ZED_ARGS=()
for arg in "$@"; do
  if [[ "${arg}" == "--print-bwrap-cmd" ]]; then
    PRINT_CMD=1
  else
    ZED_ARGS+=("${arg}")
  fi
done

if [[ "${PRINT_CMD}" -eq 0 ]]; then
  if [[ ! -x "${ZED_BIN}" ]]; then
    echo "zed-launcher: missing or non-executable ${ZED_BIN}" >&2
    exit 127
  fi
  if ! command -v bwrap >/dev/null 2>&1; then
    echo "zed-launcher: bwrap not found on PATH" >&2
    exit 127
  fi
fi

# Provision isolated 0700 runtime dirs.
mkdir -p "${ZED_DATA_DIR}/config" "${ZED_DATA_DIR}/data" "${ZED_DATA_DIR}/cache" "${ZED_DATA_DIR}/state" "${ACP_DIR}"
chmod 700 "${ZED_DATA_DIR}" "${ZED_DATA_DIR}/config" "${ZED_DATA_DIR}/data" "${ZED_DATA_DIR}/cache" "${ZED_DATA_DIR}/state" "${ACP_DIR}"

HOST_HOME="${HOME:-/home/$(id -un)}"
RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"

# Core namespace hardening (--unshare-user MUST precede --disable-userns).
BWRAP_CMD=(
  bwrap
  --unshare-net
  --unshare-user
  --disable-userns
  --new-session
  --die-with-parent
  --proc /proc
  --dev /dev
  --tmpfs /tmp
)

# Minimal read-only system mounts.
for ro_dir in /usr /bin /lib /lib64 /sbin /etc/fonts /etc/alternatives /etc/ld.so.conf.d; do
  if [[ -e "${ro_dir}" ]]; then
    BWRAP_CMD+=(--ro-bind "${ro_dir}" "${ro_dir}")
  fi
done
for ro_file in /etc/passwd /etc/group /etc/ld.so.cache /etc/ld.so.conf; do
  if [[ -e "${ro_file}" ]]; then
    BWRAP_CMD+=(--ro-bind "${ro_file}" "${ro_file}")
  fi
done

# Hardware Radeon 780M Vulkan (RADV) without software llvmpipe fallback.
if [[ -e /dev/dri ]]; then
  BWRAP_CMD+=(--dev-bind /dev/dri /dev/dri)
fi
for sys_path in /sys/dev/char /sys/devices /sys/bus/pci; do
  if [[ -e "${sys_path}" ]]; then
    BWRAP_CMD+=(--ro-bind "${sys_path}" "${sys_path}")
  fi
done

# Clean fake $HOME and clean $XDG_RUNTIME_DIR (never mount host $HOME or DBus bus).
BWRAP_CMD+=(
  --tmpfs "${HOST_HOME}"
  --tmpfs "${RUNTIME_DIR}"
  --unsetenv DISPLAY
  --unsetenv DBUS_SESSION_BUS_ADDRESS
)

# Pure Wayland display socket ONLY (never mount ${RUNTIME_DIR}/bus).
if [[ -n "${WAYLAND_DISPLAY:-}" ]]; then
  WAYLAND_SOCK="${RUNTIME_DIR}/${WAYLAND_DISPLAY}"
  if [[ -S "${WAYLAND_SOCK}" ]]; then
    BWRAP_CMD+=(--bind "${WAYLAND_SOCK}" "${WAYLAND_SOCK}")
    BWRAP_CMD+=(--setenv WAYLAND_DISPLAY "${WAYLAND_DISPLAY}")
  fi
fi

# Collect policy-driven mounts so RW workspace roots mount FIRST, then self-contained
# app/socket/staging overlays, then secret masks and RO .git/hooks overlay on top.
RW_MOUNTS=()
MASK_MOUNTS=()
RO_HOOK_MOUNTS=()

while IFS=$'\t' read -r kind target; do
  [[ -z "${kind}" || -z "${target}" ]] && continue
  case "${kind}" in
    RW_DIR)
      RW_MOUNTS+=(--bind "${target}" "${target}")
      ;;
    MASK_DIR)
      MASK_MOUNTS+=(--tmpfs "${target}")
      ;;
    MASK_FILE)
      MASK_MOUNTS+=(--ro-bind /dev/null "${target}")
      ;;
    RO_DIR)
      RO_HOOK_MOUNTS+=(--ro-bind "${target}" "${target}")
      ;;
  esac
done < <(
  python3 - "${POLICY_FILE}" "${CREDS_DIR}" "${REPO_ROOT}" "${HOST_HOME}" <<'PY'
import json
import sys
from pathlib import Path

policy_path = Path(sys.argv[1])
creds_dir = Path(sys.argv[2]).resolve(strict=False)
repo_root = Path(sys.argv[3]).resolve(strict=False)
host_home = Path(sys.argv[4]).resolve(strict=False)

allowed = []
protected = [creds_dir]
block_hooks = True

if policy_path.is_file():
    try:
        data = json.loads(policy_path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            raw_allowed = data.get("allowed_directories")
            if isinstance(raw_allowed, list):
                allowed = [
                    Path(p).expanduser().resolve(strict=False)
                    for p in raw_allowed
                    if isinstance(p, str) and p.strip()
                ]
            raw_prot = data.get("protected_directories")
            if isinstance(raw_prot, list):
                for p in raw_prot:
                    if isinstance(p, str) and p.strip():
                        protected.append(Path(p).expanduser().resolve(strict=False))
            if isinstance(data.get("block_git_hooks_write"), bool):
                block_hooks = data["block_git_hooks_write"]
    except (OSError, ValueError):
        pass

# Never mount sensitive dotfiles even if mistakenly listed in allowed_directories.
never_mount = {
    (host_home / ".ssh").resolve(strict=False),
    (host_home / ".gnupg").resolve(strict=False),
    (host_home / ".aws").resolve(strict=False),
    (host_home / ".config").resolve(strict=False),
}

def is_within(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        return False

mounted_allowed = []
for root in allowed:
    if not root.exists():
        continue
    if root in never_mount or any(is_within(root, nm) for nm in never_mount):
        continue
    if root == host_home:
        continue
    if root not in mounted_allowed:
        mounted_allowed.append(root)
        print(f"RW_DIR\t{root}")

# Deduplicate protected entries and overlay masks for any that live inside a mounted allowed root.
seen_masks = set()
def emit_mask(path: Path) -> None:
    if path in seen_masks or not path.exists():
        return
    if not any(path == root or is_within(path, root) for root in mounted_allowed):
        return
    seen_masks.add(path)
    if path.is_dir():
        print(f"MASK_DIR\t{path}")
    elif path.is_file():
        print(f"MASK_FILE\t{path}")

for p in protected:
    emit_mask(p)

# Always mask repo_root/runtime/credentials if inside a mounted allowed root.
emit_mask(creds_dir)

# Overlay read-only .git/hooks where present inside allowed roots when enabled.
# Always resolve symlinks so bwrap never mounts onto a symlink destination.
if block_hooks:
    seen_hooks = set()

    def emit_hook(hooks_path: Path) -> None:
        hooks_real = hooks_path.resolve(strict=False)
        if hooks_real in seen_hooks or not hooks_real.is_dir():
            return
        if not any(hooks_real == r or is_within(hooks_real, r) for r in mounted_allowed):
            return
        seen_hooks.add(hooks_real)
        print(f"RO_DIR\t{hooks_real}")

    for root in mounted_allowed:
        emit_hook(root / ".git" / "hooks")
        try:
            for child in root.iterdir():
                if not child.is_dir():
                    continue
                emit_hook(child / ".git" / "hooks")
        except OSError:
            pass
PY
)

# 1. Mount allowed workspace roots RW first.
if [[ "${#RW_MOUNTS[@]}" -gt 0 ]]; then
  BWRAP_CMD+=("${RW_MOUNTS[@]}")
fi

# 2. Overlay self-contained Zed app (RO), isolated XDG data, ACP socket DIRECTORY, staging dir.
BWRAP_CMD+=(
  --ro-bind "${REPO_ROOT}/zed" "${REPO_ROOT}/zed"
  --bind "${ZED_DATA_DIR}" "${ZED_DATA_DIR}"
  --bind "${ACP_DIR}" "${ACP_DIR}"
)
if [[ -d "${STAGING_DIR}" && ! -L "${STAGING_DIR}" ]]; then
  BWRAP_CMD+=(--bind "${STAGING_DIR}" "${STAGING_DIR}")
fi

# Phase 14D readiness: mount bin/ read-only (keeping symlinks intact & tamper-proof)
# and mount the resolved assistant-acp binary read-only when it lives outside bin/.
if [[ -d "${REPO_ROOT}/bin" && ! -L "${REPO_ROOT}/bin" ]]; then
  BWRAP_CMD+=(--ro-bind "${REPO_ROOT}/bin" "${REPO_ROOT}/bin")
fi
REAL_ACP=""
if [[ -e "${REPO_ROOT}/bin/assistant-acp" ]]; then
  REAL_ACP="$(readlink -f "${REPO_ROOT}/bin/assistant-acp")"
  if [[ -f "${REAL_ACP}" && "${REAL_ACP}" != "${REPO_ROOT}/bin/"* ]]; then
    BWRAP_CMD+=(--ro-bind "${REAL_ACP}" "${REAL_ACP}")
  fi
fi
RELEASE_ACP="${REPO_ROOT}/crates/target/release/assistant-acp"
if [[ -e "${RELEASE_ACP}" ]]; then
  REAL_RELEASE_ACP="$(readlink -f "${RELEASE_ACP}")"
  if [[ -f "${REAL_RELEASE_ACP}" && "${REAL_RELEASE_ACP}" != "${REAL_ACP}" && "${REAL_RELEASE_ACP}" != "${REPO_ROOT}/bin/"* ]]; then
    BWRAP_CMD+=(--ro-bind "${REAL_RELEASE_ACP}" "${REAL_RELEASE_ACP}")
  fi
fi

# 3. Overlay secret masks (dir=--tmpfs, file=--ro-bind /dev/null) and RO .git/hooks on top.
if [[ "${#MASK_MOUNTS[@]}" -gt 0 ]]; then
  BWRAP_CMD+=("${MASK_MOUNTS[@]}")
fi
if [[ "${#RO_HOOK_MOUNTS[@]}" -gt 0 ]]; then
  BWRAP_CMD+=("${RO_HOOK_MOUNTS[@]}")
fi

# Isolated XDG environment & local update explanation.
BWRAP_CMD+=(
  --setenv HOME "${HOST_HOME}"
  --setenv XDG_RUNTIME_DIR "${RUNTIME_DIR}"
  --setenv XDG_CONFIG_HOME "${ZED_DATA_DIR}/config"
  --setenv XDG_DATA_HOME "${ZED_DATA_DIR}/data"
  --setenv XDG_CACHE_HOME "${ZED_DATA_DIR}/cache"
  --setenv XDG_STATE_HOME "${ZED_DATA_DIR}/state"
  --setenv ZED_UPDATE_EXPLANATION "Managed locally in assistant-agent/zed"
)

# Final Zed command.
BWRAP_CMD+=(
  --
  "${ZED_BIN}"
  --user-data-dir "${ZED_DATA_DIR}"
  "${ZED_ARGS[@]}"
)

# Strip secret host env vars before execing bwrap.
while IFS='=' read -r var_name _; do
  case "${var_name}" in
    *KEY*|*SECRET*|*TOKEN*|*PASSWORD*|*CREDENTIAL*|AWS_*|GITHUB_*|GOOGLE_*|OPENAI_*|ANTHROPIC_*|GEMINI_*)
      unset "${var_name}" || true
      ;;
  esac
done < <(env)

if [[ "${PRINT_CMD}" -eq 1 ]]; then
  printf '%s\n' "${BWRAP_CMD[@]}"
  exit 0
fi

exec "${BWRAP_CMD[@]}"
