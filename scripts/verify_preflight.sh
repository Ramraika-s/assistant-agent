#!/usr/bin/env bash
# Strictly read-only host preflight for Phase 1 (Vulkan + Zen 4 LTO llama.cpp).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
MODELS_DIR="${REPO_ROOT}/models"

declare -a MISSING_REQUIRED_PKGS=()
declare -a MISSING_OPTIONAL_TOOLS=()
declare -a MISSING_MODELS=()

add_missing_pkg() {
    local pkg="$1"
    local existing
    for existing in "${MISSING_REQUIRED_PKGS[@]+"${MISSING_REQUIRED_PKGS[@]}"}"; do
        if [[ "${existing}" == "${pkg}" ]]; then
            return 0
        fi
    done
    MISSING_REQUIRED_PKGS+=("${pkg}")
}

format_gib() {
    local bytes="$1"
    awk -v b="${bytes}" 'BEGIN { printf "%.2f GiB (%s bytes)", b / 1073741824, b }'
}

check_cmd() {
    local cmd="$1"
    local required="$2"
    local pkg="$3"
    local version_flag="${4:---version}"
    local version_line=""

    if command -v "${cmd}" >/dev/null 2>&1; then
        version_line="$("${cmd}" "${version_flag}" 2>&1 | head -n 1 || true)"
        if [[ -n "${version_line}" ]]; then
            printf '  [OK]      %-12s %s\n' "${cmd}" "${version_line}"
        else
            printf '  [OK]      %-12s (%s)\n' "${cmd}" "$(command -v "${cmd}")"
        fi
        return 0
    fi

    if [[ "${required}" == "required" ]]; then
        printf '  [MISSING] %-12s (package: %s)\n' "${cmd}" "${pkg}"
        add_missing_pkg "${pkg}"
    else
        printf '  [MISSING] %-12s (optional)\n' "${cmd}"
        MISSING_OPTIONAL_TOOLS+=("${cmd}")
    fi
    return 1
}

section_header() {
    printf '\n=== %s ===\n' "$1"
}

# ------------------------------------------------------------------------------
# Header
# ------------------------------------------------------------------------------
OS_PRETTY="unknown"
if [[ -r /etc/os-release ]]; then
    OS_PRETTY="$(awk -F= '/^PRETTY_NAME=/ { gsub(/^"|"$/, "", $2); print $2; exit }' /etc/os-release)"
fi

printf 'assistant-agent Phase 1 Preflight\n'
printf '  Timestamp : %s\n' "$(date -Iseconds)"
printf '  Hostname  : %s\n' "$(hostname)"
printf '  OS        : %s\n' "${OS_PRETTY}"
printf '  Kernel    : %s\n' "$(uname -r)"
printf '  Repo Root : %s\n' "${REPO_ROOT}"

# ------------------------------------------------------------------------------
# (a) CPU & Zen 4 ISA flags
# ------------------------------------------------------------------------------
section_header "(a) CPU & Zen 4 ISA Flags"

CPU_MODEL="unknown"
CPU_CORES="unknown"
CPU_THREADS="unknown"
CPU_FLAGS=""

if [[ -r /proc/cpuinfo ]]; then
    CPU_MODEL="$(awk -F': ' '/^model name/ { print $2; exit }' /proc/cpuinfo || echo "unknown")"
    CPU_FLAGS="$(awk -F': ' '/^flags/ { print $2; exit }' /proc/cpuinfo || true)"
fi

if command -v lscpu >/dev/null 2>&1; then
    CPU_CORES="$(lscpu 2>/dev/null | awk -F: '/^Core\(s\) per socket:/ { gsub(/^[ \t]+/, "", $2); c=$2 } /^Socket\(s\):/ { gsub(/^[ \t]+/, "", $2); s=$2 } END { if (c != "" && s != "") print c * s; }' || true)"
fi
if [[ -z "${CPU_CORES}" || "${CPU_CORES}" == "unknown" ]] && [[ -r /proc/cpuinfo ]]; then
    CPU_CORES="$(awk -F': ' '/^cpu cores/ { print $2; exit }' /proc/cpuinfo || echo "unknown")"
fi

if command -v nproc >/dev/null 2>&1; then
    CPU_THREADS="$(nproc)"
elif [[ -r /proc/cpuinfo ]]; then
    CPU_THREADS="$(grep -c '^processor' /proc/cpuinfo || echo "unknown")"
fi

printf '  Model   : %s\n' "${CPU_MODEL}"
printf '  Cores   : %s physical / %s threads\n' "${CPU_CORES}" "${CPU_THREADS}"

for isa_flag in avx512f avx512_vnni avx512_bf16; do
    if grep -qw "${isa_flag}" <<<"${CPU_FLAGS}"; then
        printf '  [OK]      ISA flag: %s\n' "${isa_flag}"
    else
        printf '  [MISSING] ISA flag: %s\n' "${isa_flag}"
    fi
done

# ------------------------------------------------------------------------------
# (b) RAM & AMD iGPU GTT limits
# ------------------------------------------------------------------------------
section_header "(b) RAM & AMD iGPU GTT Limits"

free -h | sed 's/^/  /'

DRM_FOUND=0
for card in /sys/class/drm/card*; do
    [[ -e "${card}" ]] || continue
    card_name="$(basename "${card}")"
    # Skip connector entries like card0-DP-1
    if [[ "${card_name}" == *-* ]]; then
        continue
    fi
    [[ -d "${card}/device" ]] || continue

    vram_file="${card}/device/mem_info_vram_total"
    gtt_file="${card}/device/mem_info_gtt_total"
    if [[ -r "${vram_file}" || -r "${gtt_file}" ]]; then
        DRM_FOUND=1
        printf '  DRM Device: %s\n' "${card_name}"
        if [[ -r "${vram_file}" ]]; then
            vram_bytes="$(<"${vram_file}")"
            printf '    VRAM Total : %s\n' "$(format_gib "${vram_bytes}")"
        fi
        if [[ -r "${gtt_file}" ]]; then
            gtt_bytes="$(<"${gtt_file}")"
            printf '    GTT Total  : %s\n' "$(format_gib "${gtt_bytes}")"
        fi
    fi
done

if [[ "${DRM_FOUND}" -eq 0 ]]; then
    printf '  [INFO] No readable mem_info_vram_total / mem_info_gtt_total under /sys/class/drm/card*/device/\n'
fi

# ------------------------------------------------------------------------------
# (c) Vulkan (Mesa RADV)
# ------------------------------------------------------------------------------
section_header "(c) Vulkan (Mesa RADV)"

if command -v vulkaninfo >/dev/null 2>&1; then
    set +e
    VK_SUMMARY="$(vulkaninfo --summary 2>&1)"
    VK_RC=$?
    set -e

    if [[ "${VK_RC}" -eq 0 ]]; then
        VK_FILTERED="$(grep -E '^[[:space:]]*(apiVersion|deviceType|deviceName|driverName|driverInfo)[[:space:]]*=' <<<"${VK_SUMMARY}" || true)"
        if [[ -n "${VK_FILTERED}" ]]; then
            printf '%s\n' "${VK_FILTERED}" | sed 's/^/  /'
        else
            printf '  [INFO] vulkaninfo --summary exited 0 but matched no GPU summary lines:\n'
            printf '%s\n' "${VK_SUMMARY}" | sed 's/^/  /'
        fi
    else
        printf '  [WARN] vulkaninfo --summary exited with code %d:\n' "${VK_RC}"
        printf '%s\n' "${VK_SUMMARY}" | sed 's/^/  /'
    fi
else
    printf '  [MISSING] vulkaninfo (package: vulkan-tools)\n'
    add_missing_pkg "vulkan-tools"
fi

# ------------------------------------------------------------------------------
# (d) Build toolchain for tuned llama.cpp (Vulkan + LTO)
# ------------------------------------------------------------------------------
section_header "(d) Build Toolchain (llama.cpp Vulkan + LTO)"

check_cmd "git" "required" "git" "--version" || true
check_cmd "cmake" "required" "cmake" "--version" || true

if command -v ninja >/dev/null 2>&1; then
    check_cmd "ninja" "required" "ninja-build" "--version" || true
elif command -v ninja-build >/dev/null 2>&1; then
    check_cmd "ninja-build" "required" "ninja-build" "--version" || true
else
    printf '  [MISSING] %-12s (package: ninja-build)\n' "ninja"
    add_missing_pkg "ninja-build"
fi

check_cmd "g++" "required" "gcc-c++" "--version" || true
check_cmd "glslc" "required" "glslc" "--version" || true
check_cmd "pkg-config" "required" "pkgconf-pkg-config" "--version" || true

printf '\n  Optional / Later-Phase Tools:\n'
check_cmd "ccache" "optional" "ccache" "--version" || true
check_cmd "uv" "optional" "uv" "--version" || true
check_cmd "pnpm" "optional" "pnpm" "--version" || true
check_cmd "podman" "optional" "podman" "--version" || true

printf '\n  Headers & Libraries:\n'
HAS_PKG_CONFIG=0
if command -v pkg-config >/dev/null 2>&1; then
    HAS_PKG_CONFIG=1
fi

# vulkan-headers
if [[ -f /usr/include/vulkan/vulkan.h ]]; then
    printf '  [OK]      vulkan-headers (/usr/include/vulkan/vulkan.h)\n'
else
    printf '  [MISSING] vulkan-headers (/usr/include/vulkan/vulkan.h; package: vulkan-headers)\n'
    add_missing_pkg "vulkan-headers"
fi

# vulkan-loader-devel
if [[ "${HAS_PKG_CONFIG}" -eq 1 ]] && pkg-config --exists vulkan 2>/dev/null; then
    printf '  [OK]      vulkan (pkg-config version %s)\n' "$(pkg-config --modversion vulkan)"
elif [[ -e /usr/lib64/libvulkan.so || -e /usr/lib/libvulkan.so ]]; then
    printf '  [OK]      vulkan (libvulkan.so found)\n'
else
    printf '  [MISSING] vulkan-loader-devel (pkg-config vulkan / libvulkan.so not found)\n'
    add_missing_pkg "vulkan-loader-devel"
fi

# libcurl-devel
if [[ "${HAS_PKG_CONFIG}" -eq 1 ]] && pkg-config --exists libcurl 2>/dev/null && [[ -f /usr/include/curl/curl.h ]]; then
    printf '  [OK]      libcurl (pkg-config version %s, /usr/include/curl/curl.h)\n' "$(pkg-config --modversion libcurl)"
elif [[ -f /usr/include/curl/curl.h ]] && [[ -e /usr/lib64/libcurl.so || -e /usr/lib/libcurl.so ]]; then
    printf '  [OK]      libcurl (/usr/include/curl/curl.h & libcurl.so)\n'
else
    printf '  [MISSING] libcurl-devel (curl/curl.h or pkg-config libcurl missing)\n'
    add_missing_pkg "libcurl-devel"
fi

# shaderc / glslc (informational; glslc binary is already required above)
if [[ "${HAS_PKG_CONFIG}" -eq 1 ]] && pkg-config --exists shaderc 2>/dev/null; then
    printf '  [OK]      shaderc (pkg-config version %s)\n' "$(pkg-config --modversion shaderc)"
elif [[ -f /usr/include/shaderc/shaderc.h ]]; then
    printf '  [OK]      shaderc (/usr/include/shaderc/shaderc.h)\n'
else
    printf '  [INFO]    libshaderc-devel not detected (llama.cpp Vulkan uses glslc binary)\n'
fi

# ------------------------------------------------------------------------------
# (e) Local models check
# ------------------------------------------------------------------------------
section_header "(e) Local Models Check (./models/)"

if [[ -d "${MODELS_DIR}" ]]; then
    printf '  Contents of %s:\n' "${MODELS_DIR}"
    MODEL_FILES="$(find "${MODELS_DIR}" -maxdepth 1 -mindepth 1 -printf '%f\n' | sort || true)"
    if [[ -n "${MODEL_FILES}" ]]; then
        ls -lh "${MODELS_DIR}" | sed 's/^/    /'
    else
        printf '    (directory empty)\n'
    fi
else
    printf '  [MISSING] Directory not found: %s\n' "${MODELS_DIR}"
fi

printf '\n  Expected Models:\n'
EXPECTED_MODELS=(
    "Qwen3.5-9B-Uncensored-HauhauCS-Aggressive-Q6_K.gguf"
    "mmproj-Qwen3.5-9B-Uncensored-HauhauCS-Aggressive-BF16.gguf"
    "nomic-embed-text-v1.5.Q8_0.gguf"
)

for model_name in "${EXPECTED_MODELS[@]}"; do
    model_path="${MODELS_DIR}/${model_name}"
    if [[ -f "${model_path}" ]]; then
        model_size="$(du -h "${model_path}" | awk '{print $1}')"
        printf '  [OK]      %s (%s)\n' "${model_name}" "${model_size}"
    else
        printf '  [MISSING] %s\n' "${model_name}"
        MISSING_MODELS+=("${model_name}")
    fi
done

# ------------------------------------------------------------------------------
# (f) Actionable summary
# ------------------------------------------------------------------------------
section_header "(f) Actionable Summary"

if [[ "${#MISSING_REQUIRED_PKGS[@]}" -gt 0 ]]; then
    printf '  Missing required Fedora 45 packages (%d): %s\n' \
        "${#MISSING_REQUIRED_PKGS[@]}" "${MISSING_REQUIRED_PKGS[*]}"
    printf '  Review and run manually:\n'
    printf '    sudo dnf5 install %s\n' "${MISSING_REQUIRED_PKGS[*]}"
else
    printf '  [OK] All required Fedora 45 build packages for llama.cpp (Vulkan + LTO) are installed.\n'
fi

if [[ "${#MISSING_OPTIONAL_TOOLS[@]}" -gt 0 ]]; then
    printf '  [INFO] Missing optional/later-phase tools: %s\n' "${MISSING_OPTIONAL_TOOLS[*]}"
fi

if [[ "${#MISSING_MODELS[@]}" -gt 0 ]]; then
    printf '  [INFO] Missing expected model files in ./models/ (%d): %s\n' \
        "${#MISSING_MODELS[@]}" "${MISSING_MODELS[*]}"
fi

exit 0
