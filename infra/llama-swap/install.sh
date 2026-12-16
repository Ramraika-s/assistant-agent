#!/usr/bin/env bash
# Idempotent installer for mostlygeek/llama-swap (linux_amd64) into ./bin/llama-swap.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"
BIN_DIR="${REPO_ROOT}/bin"
TARGET_BIN="${BIN_DIR}/llama-swap"

print_version_and_help() {
    local bin_path="$1"
    printf '=== llama-swap version ===\n'
    "${bin_path}" --version 2>/dev/null || "${bin_path}" -version
    printf '\n=== llama-swap help ===\n'
    "${bin_path}" --help 2>&1 || "${bin_path}" -help 2>&1 || true
}

if [[ -x "${TARGET_BIN}" ]]; then
    if "${TARGET_BIN}" --version >/dev/null 2>&1 || "${TARGET_BIN}" -version >/dev/null 2>&1; then
        printf 'llama-swap already installed at %s; skipping download.\n' "${TARGET_BIN}"
        print_version_and_help "${TARGET_BIN}"
        exit 0
    fi
fi

mkdir -p "${BIN_DIR}"
TMP_DIR="$(mktemp -d)"
trap 'rm -rf "${TMP_DIR}"' EXIT

RELEASE_JSON="${TMP_DIR}/release.json"
API_URL="https://api.github.com/repos/mostlygeek/llama-swap/releases/latest"

printf 'Querying latest release from %s...\n' "${API_URL}"
curl -fsSL -H "Accept: application/vnd.github+json" "${API_URL}" -o "${RELEASE_JSON}"

ASSET_INFO="$(python3 - "${RELEASE_JSON}" <<'PY'
import json
import sys

with open(sys.argv[1], "r", encoding="utf-8") as fh:
    data = json.load(fh)

assets = data.get("assets", [])
candidates = []
for asset in assets:
    name = asset.get("name", "")
    url = asset.get("browser_download_url", "")
    lower = name.lower()
    if "linux_amd64" not in lower:
        continue
    if any(lower.endswith(ext) for ext in (".sha256", ".sig", ".minisig", ".sbom", ".txt")):
        continue
    candidates.append((0 if lower.endswith(".tar.gz") else 1, name, url))

if not candidates:
    sys.stderr.write("ERROR: No linux_amd64 asset found in latest mostlygeek/llama-swap release.\n")
    sys.exit(1)

candidates.sort(key=lambda item: item[0])
_, best_name, best_url = candidates[0]
print(f"{best_name}\t{best_url}")
PY
)"

ASSET_NAME="${ASSET_INFO%%$'\t'*}"
ASSET_URL="${ASSET_INFO#*$'\t'}"

printf 'Downloading %s...\n' "${ASSET_NAME}"
ARCHIVE_PATH="${TMP_DIR}/${ASSET_NAME}"
curl -fsSL -L "${ASSET_URL}" -o "${ARCHIVE_PATH}"

if [[ "${ASSET_NAME}" == *.tar.gz || "${ASSET_NAME}" == *.tgz ]]; then
    EXTRACT_DIR="${TMP_DIR}/extracted"
    mkdir -p "${EXTRACT_DIR}"
    tar -xzf "${ARCHIVE_PATH}" -C "${EXTRACT_DIR}"
    FOUND_BIN="$(find "${EXTRACT_DIR}" -type f -name 'llama-swap' | head -n 1 || true)"
    if [[ -z "${FOUND_BIN}" ]]; then
        printf 'ERROR: llama-swap binary not found inside %s\n' "${ASSET_NAME}" >&2
        exit 1
    fi
    cp "${FOUND_BIN}" "${TARGET_BIN}"
else
    cp "${ARCHIVE_PATH}" "${TARGET_BIN}"
fi

chmod +x "${TARGET_BIN}"
printf 'Installed llama-swap to %s\n\n' "${TARGET_BIN}"
print_version_and_help "${TARGET_BIN}"
