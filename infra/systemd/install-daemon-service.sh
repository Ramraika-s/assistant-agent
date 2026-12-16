#!/usr/bin/env bash
# Idempotently symlink assistant-agent-daemon.service into ~/.config/systemd/user/ and reload systemd --user.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
UNIT_NAME="assistant-agent-daemon.service"
SOURCE_UNIT="${SCRIPT_DIR}/${UNIT_NAME}"
SYSTEMD_XDG_CONFIG_HOME="$(systemctl --user show-environment 2>/dev/null | sed -n 's/^XDG_CONFIG_HOME=//p' | head -n 1 || true)"
SYSTEMD_HOME="$(systemctl --user show-environment 2>/dev/null | sed -n 's/^HOME=//p' | head -n 1 || true)"
if [[ -n "${SYSTEMD_XDG_CONFIG_HOME}" ]]; then
    TARGET_DIR="${SYSTEMD_XDG_CONFIG_HOME}/systemd/user"
elif [[ -n "${SYSTEMD_HOME}" ]]; then
    TARGET_DIR="${SYSTEMD_HOME}/.config/systemd/user"
else
    TARGET_DIR="${XDG_CONFIG_HOME:-${HOME}/.config}/systemd/user"
fi
TARGET_LINK="${TARGET_DIR}/${UNIT_NAME}"

if [[ ! -f "${SOURCE_UNIT}" ]]; then
    printf 'ERROR: Unit file not found: %s\n' "${SOURCE_UNIT}" >&2
    exit 1
fi

mkdir -p "${TARGET_DIR}"

if [[ -e "${TARGET_LINK}" && ! -L "${TARGET_LINK}" ]]; then
    printf 'ERROR: Refusing to overwrite existing non-symlink file: %s\n' "${TARGET_LINK}" >&2
    exit 1
fi

ln -sfn "${SOURCE_UNIT}" "${TARGET_LINK}"
printf 'Symlinked %s -> %s\n' "${TARGET_LINK}" "${SOURCE_UNIT}"

systemctl --user daemon-reload
printf 'Reloaded systemd --user daemon.\n\n'

printf 'Next commands:\n'
printf '  systemctl --user enable --now %s\n' "${UNIT_NAME}"
printf '  systemctl --user status %s\n' "${UNIT_NAME}"
printf '  journalctl --user -u %s -n 30\n' "${UNIT_NAME}"
