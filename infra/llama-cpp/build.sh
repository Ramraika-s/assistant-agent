#!/usr/bin/env bash
# Idempotent source build for llama.cpp tuned for AMD Ryzen 7 8840HS (Zen 4) + Radeon 780M (Vulkan RADV).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"
LLAMA_DIR="${REPO_ROOT}/llama.cpp"
BUILD_DIR="${LLAMA_DIR}/build"
BIN_DIR="${REPO_ROOT}/bin"

if [[ ! -d "${LLAMA_DIR}/.git" ]]; then
    printf 'Cloning upstream llama.cpp (--depth 1) into %s...\n' "${LLAMA_DIR}"
    git clone --depth 1 https://github.com/ggml-org/llama.cpp.git "${LLAMA_DIR}"
else
    printf 'Using existing llama.cpp checkout at %s\n' "${LLAMA_DIR}"
fi

LLAMA_COMMIT="$(git -C "${LLAMA_DIR}" rev-parse HEAD)"
LLAMA_ONELINE="$(git -C "${LLAMA_DIR}" log -1 --oneline)"
printf 'llama.cpp commit: %s (%s)\n' "${LLAMA_COMMIT}" "${LLAMA_ONELINE}"

CMAKE_FLAGS=(
    -G Ninja
    -DCMAKE_BUILD_TYPE=Release
    -DGGML_VULKAN=ON
    -DGGML_NATIVE=ON
    -DGGML_LTO=ON
    -DGGML_CCACHE=ON
    -DLLAMA_BUILD_TESTS=OFF
    -DLLAMA_BUILD_EXAMPLES=OFF
    -DLLAMA_BUILD_SERVER=ON
)

printf 'Configuring CMake into %s...\n' "${BUILD_DIR}"
cmake -S "${LLAMA_DIR}" -B "${BUILD_DIR}" "${CMAKE_FLAGS[@]}"

JOBS="$(nproc)"
printf 'Building llama-server, llama-bench, llama-cli with %s parallel jobs...\n' "${JOBS}"
cmake --build "${BUILD_DIR}" --target llama-server llama-bench llama-cli -j "${JOBS}"

mkdir -p "${BIN_DIR}"
for target in llama-server llama-bench llama-cli; do
    if [[ ! -x "${BUILD_DIR}/bin/${target}" ]]; then
        printf 'ERROR: Expected binary not found: %s\n' "${BUILD_DIR}/bin/${target}" >&2
        exit 1
    fi
    ln -sfn "../llama.cpp/build/bin/${target}" "${BIN_DIR}/${target}"
done

printf '\n=== Build Summary ===\n'
printf 'Commit      : %s\n' "${LLAMA_COMMIT}"
printf 'CMake Flags : %s\n' "${CMAKE_FLAGS[*]}"
printf 'Binaries    : %s/{llama-server,llama-bench,llama-cli}\n' "${BIN_DIR}"
"${BIN_DIR}/llama-server" --version
