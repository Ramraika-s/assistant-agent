#!/usr/bin/env bash
# Radeon 780M (Vulkan RADV) benchmark suite for Qwen3.5-9B Q6_K.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
BIN_DIR="${REPO_ROOT}/bin"
MODEL_PATH="${REPO_ROOT}/models/Qwen3.5-9B-Uncensored-HauhauCS-Aggressive-Q6_K.gguf"

for req in "${BIN_DIR}/llama-server" "${BIN_DIR}/llama-bench" "${MODEL_PATH}"; do
    if [[ ! -e "${req}" ]]; then
        printf 'ERROR: Required file missing: %s\n' "${req}" >&2
        exit 1
    fi
done

printf '=== Device Discovery (./bin/llama-server --list-devices) ===\n'
DEVICE_LIST="$("${BIN_DIR}/llama-server" --list-devices 2>&1)"
printf '%s\n' "${DEVICE_LIST}"

RADV_LINE="$(grep -i 'AMD Radeon 780M' <<<"${DEVICE_LIST}" | grep -vi 'llvmpipe' | head -n 1 || true)"
if [[ -z "${RADV_LINE}" ]]; then
    RADV_LINE="$(grep -i 'RADV PHOENIX' <<<"${DEVICE_LIST}" | grep -vi 'llvmpipe' | head -n 1 || true)"
fi

if [[ -z "${RADV_LINE}" ]]; then
    printf 'ERROR: AMD Radeon 780M (RADV PHOENIX) Vulkan device not found; refusing to fall back to llvmpipe/CPU.\n' >&2
    exit 1
fi

VK_DEV="$(sed -nE 's/^[[:space:]]*(Vulkan[0-9]+):.*/\1/p' <<<"${RADV_LINE}")"
if [[ -z "${VK_DEV}" ]]; then
    printf 'ERROR: Could not parse Vulkan device index from line: %s\n' "${RADV_LINE}" >&2
    exit 1
fi

VK_IDX="${VK_DEV#Vulkan}"
export GGML_VK_VISIBLE_DEVICES="${VK_IDX}"
printf '\nSelected device: %s (GGML_VK_VISIBLE_DEVICES=%s) — llvmpipe excluded.\n' "${VK_DEV}" "${GGML_VK_VISIBLE_DEVICES}"

printf '\n=== Memory Snapshot (Before) ===\n'
free -h

printf '\n=== Test A: f16 KV Cache, Flash Attention ON (-ngl 99 -t 8 -fa 1 -ctk f16 -ctv f16 -p 512 -n 128 -r 3) ===\n'
"${BIN_DIR}/llama-bench" -m "${MODEL_PATH}" -ngl 99 -t 8 -fa 1 -ctk f16 -ctv f16 -p 512 -n 128 -r 3

printf '\n=== Test B: bf16 KV Cache, Flash Attention ON (-ngl 99 -t 8 -fa 1 -ctk bf16 -ctv bf16 -p 512 -n 128 -r 3) ===\n'
set +e
TEST_B_OUT="$("${BIN_DIR}/llama-bench" -m "${MODEL_PATH}" -ngl 99 -t 8 -fa 1 -ctk bf16 -ctv bf16 -p 512 -n 128 -r 3 2>&1)"
TEST_B_RC=$?
set -e
printf '%s\n' "${TEST_B_OUT}"
if [[ "${TEST_B_RC}" -ne 0 ]]; then
    printf '[INFO] Test B (bf16 KV) exited with code %d on Vulkan; continuing to Test C.\n' "${TEST_B_RC}"
fi

printf '\n=== Test C: Deeper Context Sanity Check (-d 4096, f16 KV, FA ON, -r 2) ===\n'
"${BIN_DIR}/llama-bench" -m "${MODEL_PATH}" -ngl 99 -t 8 -fa 1 -ctk f16 -ctv f16 -p 512 -n 128 -d 4096 -r 2

printf '\n=== Memory Snapshot (After) ===\n'
free -h
