# 0005 — Disable startup remote ACP registry fetch

- **Patch file:** `_assistant_export/patches/zed/0005-Disable-startup-remote-ACP-registry-fetch.patch`
- **Base tag:** `v1.33.0` (`3b41dc26161f439597e42a189131869c46775d8c`)

## Purpose & Security Rationale
During Phase 4.2 `strace` auditing inside `bwrap --unshare-net` (once Patch `0004` eliminated all localhost LLM probes), Zed still issued two DNS queries (`127.0.0.1:53`) for `cdn.agentclientprotocol.com` on startup to fetch `https://cdn.agentclientprotocol.com/registry/v1/latest/registry.json`. This patch disables that automatic startup fetch so a clean launch emits **zero** `AF_INET`/`AF_INET6` connect/send/DNS syscalls.

## Exact File & Lines Modified
- `crates/project/src/agent_registry_store.rs` (lines 150–154, inside `AgentRegistryStore::init_global`): removed the automatic `if store.agents.is_empty() { store.refresh(cx); }` call triggered on startup.

## Rebase Risk & Conflict Resolution
- **Very low risk.** Single 5-line block removal inside `AgentRegistryStore::init_global`.
- On future `vX.Y.Z` tags, ensure `init_global` creates and registers `GlobalAgentRegistryStore` without calling `store.refresh(cx)` automatically.

## Why Custom ACP Servers Remain Unaffected
- Local user-configured `"agent_servers"` entries with `"type": "custom"` (such as `"Assistant Agent"`) are loaded directly from `settings.json` and spawned over stdio via `crates/agent_servers/src/custom.rs` and `crates/agent_servers/src/acp/transport.rs::spawn_stdio`, never through `AgentRegistryStore::refresh`.
- Agent Panel (`crates/agent_ui/src/agent_panel.rs`) and ACP connection/transport modules remain 100% untouched.

## Verification
- `git am --3way` replays cleanly onto `0004`.
- Verified via `./_assistant_export/scripts/verify-zed.sh` Gate D1 (`0` `AF_INET`/`AF_INET6` connect/send attempts and `0` DNS port 53 attempts under `strace` inside `bwrap --unshare-net`).
