#!/usr/bin/env bash
# Idempotently symlink Plasma 6 KRunner .desktop plugin and systemd --user unit, then reload systemd --user.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"

UNIT_NAME="assistant-agent-krunner.service"
SOURCE_UNIT="${SCRIPT_DIR}/${UNIT_NAME}"

DESKTOP_NAME="plasma-runner-assistant-agent.desktop"
SOURCE_DESKTOP="${REPO_ROOT}/clients/kde_krunner/${DESKTOP_NAME}"

SYSTEMD_HOME="$(systemctl --user show-environment 2>/dev/null | sed -n 's/^HOME=//p' | head -n 1 || true)"
SYSTEMD_XDG_CONFIG_HOME="$(systemctl --user show-environment 2>/dev/null | sed -n 's/^XDG_CONFIG_HOME=//p' | head -n 1 || true)"
SYSTEMD_XDG_DATA_HOME="$(systemctl --user show-environment 2>/dev/null | sed -n 's/^XDG_DATA_HOME=//p' | head -n 1 || true)"

USER_HOME="${SYSTEMD_HOME:-${HOME}}"
if [[ -n "${SYSTEMD_XDG_CONFIG_HOME}" ]]; then
    CONFIG_HOME="${SYSTEMD_XDG_CONFIG_HOME}"
elif [[ -n "${SYSTEMD_HOME}" ]]; then
    CONFIG_HOME="${SYSTEMD_HOME}/.config"
else
    CONFIG_HOME="${XDG_CONFIG_HOME:-${USER_HOME}/.config}"
fi

if [[ -n "${SYSTEMD_XDG_DATA_HOME}" ]]; then
    DATA_HOME="${SYSTEMD_XDG_DATA_HOME}"
elif [[ -n "${SYSTEMD_HOME}" ]]; then
    DATA_HOME="${SYSTEMD_HOME}/.local/share"
else
    DATA_HOME="${XDG_DATA_HOME:-${USER_HOME}/.local/share}"
fi

TARGET_UNIT_DIR="${CONFIG_HOME}/systemd/user"
TARGET_UNIT="${TARGET_UNIT_DIR}/${UNIT_NAME}"

TARGET_PLUGIN_DIR="${DATA_HOME}/krunner/dbusplugins"
TARGET_DESKTOP="${TARGET_PLUGIN_DIR}/${DESKTOP_NAME}"

for src in "${SOURCE_UNIT}" "${SOURCE_DESKTOP}"; do
    if [[ ! -f "${src}" ]]; then
        printf 'ERROR: Required source file not found: %s\n' "${src}" >&2
        exit 1
    fi
done

mkdir -p "${TARGET_UNIT_DIR}" "${TARGET_PLUGIN_DIR}"

for target in "${TARGET_UNIT}" "${TARGET_DESKTOP}"; do
    if [[ -e "${target}" && ! -L "${target}" ]]; then
        printf 'ERROR: Refusing to overwrite existing non-symlink file: %s\n' "${target}" >&2
        exit 1
    fi
done

ln -sfn "${SOURCE_DESKTOP}" "${TARGET_DESKTOP}"
printf 'Symlinked %s -> %s\n' "${TARGET_DESKTOP}" "${SOURCE_DESKTOP}"

ln -sfn "${SOURCE_UNIT}" "${TARGET_UNIT}"
printf 'Symlinked %s -> %s\n' "${TARGET_UNIT}" "${SOURCE_UNIT}"

systemctl --user daemon-reload
printf 'Reloaded systemd --user daemon.\n\n'

printf 'Next commands:\n'
printf '  systemctl --user enable --now %s\n' "${UNIT_NAME}"
printf '  systemctl --user status %s\n' "${UNIT_NAME}"
printf '  busctl --user introspect org.assistantagent.KRunner /KRunner\n'
printf '  kquitapp6 krunner\n'
