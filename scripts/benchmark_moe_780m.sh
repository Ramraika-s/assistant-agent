#!/usr/bin/env bash
# Radeon 780M (Vulkan RADV) benchmark for MoE models: gpt-oss-20b & Ling-3.0-tiny.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
BIN_DIR="${REPO_ROOT}/bin"
MODEL_PRIMARY="${REPO_ROOT}/models/gpt-oss-20b-Derestricted-MXFP4_MOE.gguf"
MODEL_FAST="${REPO_ROOT}/models/Ling-3.0-tiny-abliterated-APEX-I-Quality.gguf"

for req in "${BIN_DIR}/llama-server" "${BIN_DIR}/llama-bench" "${MODEL_PRIMARY}" "${MODEL_FAST}"; do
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

printf '\n=== MoE Benchmark A: gpt-oss-20b-Derestricted-MXFP4_MOE (-ngl 99 -t 8 -fa 1 -p 512 -n 128 -r 3) ===\n'
"${BIN_DIR}/llama-bench" -m "${MODEL_PRIMARY}" -ngl 99 -t 8 -fa 1 -p 512 -n 128 -r 3

printf '\n=== MoE Benchmark B: Ling-3.0-tiny-abliterated-APEX-I-Quality (-ngl 99 -t 8 -fa 1 -p 512 -n 128 -r 3) ===\n'
"${BIN_DIR}/llama-bench" -m "${MODEL_FAST}" -ngl 99 -t 8 -fa 1 -p 512 -n 128 -r 3

printf '\n=== Memory Snapshot (After) ===\n'
free -h
