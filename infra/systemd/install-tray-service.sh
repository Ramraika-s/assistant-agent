#!/usr/bin/env bash
# Idempotently symlink assistant-agent-tray.service into ~/.config/systemd/user/ and reload systemd --user.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
UNIT_NAME="assistant-agent-tray.service"
SOURCE_UNIT="${SCRIPT_DIR}/${UNIT_NAME}"

SYSTEMD_HOME="$(systemctl --user show-environment 2>/dev/null | sed -n 's/^HOME=//p' | head -n 1 || true)"
SYSTEMD_XDG_CONFIG_HOME="$(systemctl --user show-environment 2>/dev/null | sed -n 's/^XDG_CONFIG_HOME=//p' | head -n 1 || true)"

USER_HOME="${SYSTEMD_HOME:-${HOME}}"
if [[ -n "${SYSTEMD_XDG_CONFIG_HOME}" ]]; then
    CONFIG_HOME="${SYSTEMD_XDG_CONFIG_HOME}"
elif [[ -n "${SYSTEMD_HOME}" ]]; then
    CONFIG_HOME="${SYSTEMD_HOME}/.config"
else
    CONFIG_HOME="${XDG_CONFIG_HOME:-${USER_HOME}/.config}"
fi

TARGET_DIR="${CONFIG_HOME}/systemd/user"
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
printf '  busctl --user introspect org.assistantagent.Tray /StatusNotifierItem\n'
