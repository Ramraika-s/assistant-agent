#!/usr/bin/env bash
# Idempotently render runtime/searxng/settings.yml, symlink the SearXNG Podman Quadlet,
# and reload systemd --user.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"
QUADLET_NAME="assistant-agent-searxng.container"
SOURCE_QUADLET="${SCRIPT_DIR}/${QUADLET_NAME}"
TEMPLATE_FILE="${SCRIPT_DIR}/searxng/settings.yml.template"
RUNTIME_DIR="${REPO_ROOT}/runtime/searxng"
SETTINGS_FILE="${RUNTIME_DIR}/settings.yml"

SYSTEMD_XDG_CONFIG_HOME="$(systemctl --user show-environment 2>/dev/null | sed -n 's/^XDG_CONFIG_HOME=//p' | head -n 1 || true)"
SYSTEMD_HOME="$(systemctl --user show-environment 2>/dev/null | sed -n 's/^HOME=//p' | head -n 1 || true)"
if [[ -n "${SYSTEMD_XDG_CONFIG_HOME}" ]]; then
    CONFIG_BASE="${SYSTEMD_XDG_CONFIG_HOME}"
elif [[ -n "${SYSTEMD_HOME}" ]]; then
    CONFIG_BASE="${SYSTEMD_HOME}/.config"
else
    CONFIG_BASE="${XDG_CONFIG_HOME:-${HOME}/.config}"
fi

TARGET_DIR="${CONFIG_BASE}/containers/systemd"
TARGET_LINK="${TARGET_DIR}/${QUADLET_NAME}"

if [[ ! -f "${SOURCE_QUADLET}" ]]; then
    printf 'ERROR: Quadlet file not found: %s\n' "${SOURCE_QUADLET}" >&2
    exit 1
fi

if [[ ! -f "${TEMPLATE_FILE}" ]]; then
    printf 'ERROR: SearXNG settings template not found: %s\n' "${TEMPLATE_FILE}" >&2
    exit 1
fi

mkdir -p "${RUNTIME_DIR}"
mkdir -p "${TARGET_DIR}"

if [[ -f "${SETTINGS_FILE}" ]]; then
    printf 'Preserving existing SearXNG settings: %s\n' "${SETTINGS_FILE}"
else
    SECRET_KEY="$(python3 -c 'import secrets; print(secrets.token_hex(32))')"
    python3 -c '
import pathlib, sys
tpl = pathlib.Path(sys.argv[1]).read_text(encoding="utf-8")
out = pathlib.Path(sys.argv[2])
out.write_text(tpl.replace("__SEARXNG_SECRET__", sys.argv[3]), encoding="utf-8")
' "${TEMPLATE_FILE}" "${SETTINGS_FILE}" "${SECRET_KEY}"
    chmod 644 "${SETTINGS_FILE}"
    printf 'Generated SearXNG settings with fresh secret: %s\n' "${SETTINGS_FILE}"
fi

if [[ -e "${TARGET_LINK}" && ! -L "${TARGET_LINK}" ]]; then
    printf 'ERROR: Refusing to overwrite existing non-symlink file: %s\n' "${TARGET_LINK}" >&2
    exit 1
fi

ln -sfn "${SOURCE_QUADLET}" "${TARGET_LINK}"
printf 'Symlinked %s -> %s\n' "${TARGET_LINK}" "${SOURCE_QUADLET}"

systemctl --user daemon-reload
printf 'Reloaded systemd --user daemon.\n\n'

printf 'Next commands:\n'
printf '  systemctl --user start assistant-agent-searxng.service\n'
printf '  systemctl --user status assistant-agent-searxng.service\n'
printf '  ss -tlnp | grep 8888\n'
printf "  curl -sS 'http://127.0.0.1:8888/search?q=fedora+linux&format=json' | head -c 400\n"
