#!/usr/bin/env bash
# Launch @playwright/mcp over stdio in headed KDE Wayland mode with an isolated profile.
# stdout is reserved strictly for MCP JSON-RPC frames; any diagnostics must go to stderr.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"
PROFILE_DIR="${REPO_ROOT}/runtime/browser-profile"
BROWSERS_DIR="${REPO_ROOT}/runtime/playwright-browsers"
ARTIFACTS_DIR="${REPO_ROOT}/runtime/browser-artifacts"
CONFIG_FILE="${SCRIPT_DIR}/playwright-mcp.config.json"
MCP_BIN="${SCRIPT_DIR}/node_modules/.bin/playwright-mcp"

if [[ ! -x "${MCP_BIN}" ]]; then
    printf 'ERROR: playwright-mcp binary not found at %s\n' "${MCP_BIN}" >&2
    exit 1
fi

if [[ ! -f "${CONFIG_FILE}" ]]; then
    printf 'ERROR: playwright-mcp config not found at %s\n' "${CONFIG_FILE}" >&2
    exit 1
fi

mkdir -p "${PROFILE_DIR}" "${BROWSERS_DIR}"
mkdir -p -m 0700 "${ARTIFACTS_DIR}"
chmod 0700 "${ARTIFACTS_DIR}"
export PLAYWRIGHT_BROWSERS_PATH="${BROWSERS_DIR}"

exec "${MCP_BIN}" --config "${CONFIG_FILE}" "$@"
