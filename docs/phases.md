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

- **OS / Kernel (`uname -r`, `/etc/fedora-release`):** `TBD`
- **GPU & Mesa/RADV Driver (`vulkaninfo --summary`):** `TBD`
- **Build Toolchain (`cmake`, `gcc`/`g++`, `ninja`):** `TBD`

```text
# Paste raw preflight output here during Phase 1
```

### `llama.cpp` Git Commit Hash & CMake Flags

- **Upstream Commit Hash:** `TBD`
- **Build Date:** `TBD`
- **CMake Flags:** `-DGGML_VULKAN=ON -DGGML_NATIVE=ON -DGGML_LTO=ON` *(verify/update with exact flags used)*
- **Symlinked `./bin/` Outputs:** `TBD`

### `llama-bench` Metrics

| Date | Model / Quant | Context / Batch | Prefill (tok/s) | Decode (tok/s) | Peak RAM (GiB) | Notes |
| --- | --- | --- | --- | --- | --- | --- |
| TBD | TBD | TBD | TBD | TBD | TBD | Placeholder |
