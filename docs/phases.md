# Phases & Benchmark Log

## Phase Status

| Phase | Scope | Status | Notes |
| --- | --- | --- | --- |
| Phase 0 | Repo bootstrap (`AGENTS.md`, `.gitignore`, `docs/`) | In Progress | Task 0.1 (Repository Bootstrap) |
| Phase 1 | Source-built Vulkan + Zen 4 LTO `llama.cpp` + `llama-swap` + `systemd --user` + 780M benchmark | Pending | — |
| Phase 2 | Core Daemon + Policy Gatekeeper + SQLite Audit + `mcp-fedora-sys` + `mcp-dev` + Local Web UI | Pending | — |
| Phase 3 | Playwright MCP (isolated profile) + SearXNG (rootless Podman) + `mcp-files-rag` | Pending | — |
| Phase 4 | `mcp-kde-wayland` + KRunner D-Bus + Approve/Deny notifications + Tray + `systemd --user` timers | Pending | — |
| Phase 5 | Push-to-talk Voice (`PipeWire` + `whisper.cpp` + `Kokoro`/`Piper`) + optional ROCm benchmark | Pending | — |

---

## Phase 1 — Build & Benchmark Records

### Host Vulkan / Fedora Preflight Output

- **OS / Kernel:** Fedora Linux 45 (KDE Plasma Desktop Edition), `7.3.8-300.fc45.x86_64`
- **CPU:** AMD Ryzen 7 8840HS w/ Radeon 780M Graphics (8 physical cores / 16 threads; `avx512f`, `avx512_vnni`, `avx512_bf16`)
- **Memory & iGPU GTT:** 30 GiB system RAM (`card1`: 0.50 GiB VRAM, 24.00 GiB GTT)
- **GPU & Mesa/RADV Driver (`vulkaninfo --summary`):** `AMD Radeon 780M Graphics (RADV PHOENIX)`, `radv`, `Mesa 26.2.8`, Vulkan `1.4.354`
- **Build Toolchain:** `git 2.56.1`, `cmake 4.3.0`, `ninja 1.13.2`, `g++ (GCC) 16.2.1`, `glslc` (`shaderc v2026.4`), `pkg-config 2.5.1`, `ccache 4.13.6`, `vulkan 1.4.363`, `libcurl 8.21.0`

### `llama.cpp` Git Commit Hash & CMake Flags

- **Upstream Commit Hash:** `08c00f2becc85024ef5cb4d705e402bf9a65b0a0` (`08c00f2 mtmd : cast F32 K/V to F16 before attention permutation (#34737)`)
- **Build Date:** 2026-12-16
- **CMake Flags:** `-G Ninja -DCMAKE_BUILD_TYPE=Release -DGGML_VULKAN=ON -DGGML_NATIVE=ON -DGGML_LTO=ON -DGGML_CCACHE=ON -DLLAMA_BUILD_TESTS=OFF -DLLAMA_BUILD_EXAMPLES=OFF -DLLAMA_BUILD_SERVER=ON`
- **`./bin/llama-server --version`:** `version: 1.1.1-dev (build 1, commit 08c00f2)` (`built with GNU 16.2.1 for Linux x86_64`)
- **Symlinked `./bin/` Outputs:** `./bin/llama-server`, `./bin/llama-bench`, `./bin/llama-cli` -> `../llama.cpp/build/bin/*`

### `llama-bench` Metrics

Device selected: `Vulkan0: AMD Radeon 780M Graphics (RADV PHOENIX) (25088 MiB, 24183 MiB free)` (`GGML_VK_VISIBLE_DEVICES=0`, `llvmpipe` excluded).

| Date | Model / Quant | Context / Batch | Prefill (tok/s) | Decode (tok/s) | Peak RAM (GiB) | Notes |
| --- | --- | --- | --- | --- | --- | --- |
| 2026-12-16 | `Qwen3.5-9B-Uncensored-HauhauCS-Aggressive-Q6_K.gguf` (`6.84 GiB`, `8.95 B`) | `p=512, n=128, d=0, r=3` (`f16` KV, FA=1, `-ngl 99 -t 8`) | `245.25 ± 0.79` | `5.69 ± 0.00` | `~6.84 GiB` model (host `free -h`: `6.8Gi` -> `4.9Gi` used) | Test A (`f16` KV) |
| 2026-12-16 | `Qwen3.5-9B-Uncensored-HauhauCS-Aggressive-Q6_K.gguf` (`6.84 GiB`, `8.95 B`) | `p=512, n=128, d=0, r=3` (`bf16` KV, FA=1, `-ngl 99 -t 8`) | `227.19 ± 1.03` | `5.67 ± 0.01` | `~6.84 GiB` model | Test B (`bf16` KV) |
| 2026-12-16 | `Qwen3.5-9B-Uncensored-HauhauCS-Aggressive-Q6_K.gguf` (`6.84 GiB`, `8.95 B`) | `p=512, n=128, d=4096, r=2` (`f16` KV, FA=1, `-ngl 99 -t 8`) | `219.64 ± 3.18` | `5.56 ± 0.00` | `~6.84 GiB` model | Test C (`d=4096`, `f16` KV) |

```text
=== Test A: f16 KV Cache, Flash Attention ON (-ngl 99 -t 8 -fa 1 -ctk f16 -ctv f16 -p 512 -n 128 -r 3) ===
| model                          |       size |     params | backend    | ngl |  fa |            test |                  t/s |
| ------------------------------ | ---------: | ---------: | ---------- | --: | --: | --------------: | -------------------: |
| qwen35 9B Q6_K                 |   6.84 GiB |     8.95 B | Vulkan     |  99 |   1 |           pp512 |        245.25 ± 0.79 |
| qwen35 9B Q6_K                 |   6.84 GiB |     8.95 B | Vulkan     |  99 |   1 |           tg128 |          5.69 ± 0.00 |

=== Test B: bf16 KV Cache, Flash Attention ON (-ngl 99 -t 8 -fa 1 -ctk bf16 -ctv bf16 -p 512 -n 128 -r 3) ===
| model                          |       size |     params | backend    | ngl | type_k | type_v |  fa |            test |                  t/s |
| ------------------------------ | ---------: | ---------: | ---------- | --: | -----: | -----: | --: | --------------: | -------------------: |
| qwen35 9B Q6_K                 |   6.84 GiB |     8.95 B | Vulkan     |  99 |   bf16 |   bf16 |   1 |           pp512 |        227.19 ± 1.03 |
| qwen35 9B Q6_K                 |   6.84 GiB |     8.95 B | Vulkan     |  99 |   bf16 |   bf16 |   1 |           tg128 |          5.67 ± 0.01 |

=== Test C: Deeper Context Sanity Check (-d 4096, f16 KV, FA ON, -r 2) ===
| model                          |       size |     params | backend    | ngl |  fa |            test |                  t/s |
| ------------------------------ | ---------: | ---------: | ---------- | --: | --: | --------------: | -------------------: |
| qwen35 9B Q6_K                 |   6.84 GiB |     8.95 B | Vulkan     |  99 |   1 |   pp512 @ d4096 |        219.64 ± 3.18 |
| qwen35 9B Q6_K                 |   6.84 GiB |     8.95 B | Vulkan     |  99 |   1 |   tg128 @ d4096 |          5.56 ± 0.00 |
```

### `llama-swap` & Tool-Calling Verification (Task 1.3)

- **`llama-swap` Version:** `version: v283 (e1bd8cb), built at 2026-12-15T05:34:18Z` (`./bin/llama-swap -version`)
- **Binding & Config Validation:** `config is valid: 3 model(s), 0 peer(s)`; verified listening strictly on `127.0.0.1:8080` (`ss -tlnp | grep 8080`)
- **Configured Profiles (`infra/llama-swap/config.yaml`):**
  - `qwen35-primary` (`ttl: 300`, `GGML_VK_VISIBLE_DEVICES=0`, `-c 32768 -fa on -ctk bf16 -ctv bf16 --jinja --reasoning-format deepseek`, exclusive group `chat`)
  - `qwen35-vision` (`ttl: 180`, `GGML_VK_VISIBLE_DEVICES=0`, adds `--mmproj`, exclusive group `chat`)
  - `embed-nomic` (`ttl: 300`, `GGML_VK_VISIBLE_DEVICES=0`, `--embeddings --pooling mean -c 8192`, non-exclusive group `embeddings`, `persistent: false`)

| Check | Model / Mode | Result | Latency | Tokens / Details |
| --- | --- | --- | --- | --- |
| Check 1 — Non-Thinking Tool Call | `qwen35-primary` (`enable_thinking: false`) | PASS | `16.11s` (includes cold load) | `prompt=301`, `completion=32`, called `check_systemd_unit({"unit":"firewalld.service"})`, no `<think>` output |
| Check 2 — Thinking-Mode Tool Call | `qwen35-primary` (`enable_thinking: true`) | PASS | `13.55s` | `prompt=363`, `completion=67`, `reasoning_content chars=185`, `finish_reason="tool_calls"`, called `check_disk_usage({"path":"/"})`, `delete_path` not called |
| Check 3 — Local Embeddings | `embed-nomic` (`/v1/embeddings`) | PASS | `1.36s` | `prompt=11`, `768`-dim float vector |
