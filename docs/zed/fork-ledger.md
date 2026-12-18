# Zed Fork Audit Ledger

Tracks each deployed binary build copied into gitignored `./zed/` from `/home/shivam/Desktop/zed`.

## Deployment History

| Build Date (UTC) | Upstream Tag / SHA | Patches Applied | `zed/bin/zed` SHA-256 | `zed/libexec/zed-editor` SHA-256 | Security / Egress Verification | Notes |
| --- | --- | --- | --- | --- | --- | --- |
| *(pending first build)* | — | — | — | — | Pending | Awaiting manual copy from `/home/shivam/Desktop/zed` |

## Security & Egress Verification Checklist

For every entry added above, confirm before marking verified:

- [ ] Built from pinned upstream SHA with only registered patches in [patches.md](patches.md).
- [ ] Launched with `--user-data-dir runtime/zed-data` and `ZED_UPDATE_EXPLANATION` set.
- [ ] Telemetry (`diagnostics: false`, `metrics: false`) and edit predictions (`"none"`) enforced.
- [ ] `session.trust_all_worktrees` is `false`.
- [ ] `auto_install_extensions` and `auto_update_extensions` are `{}`.
- [ ] `agent_servers["Assistant Agent"]` points to `/home/shivam/Desktop/assistant-agent/bin/assistant-acp`.
- [ ] No unexpected outbound network connections on cold startup.
- [ ] SHA-256 checksums recorded above match `sha256sum zed/bin/zed zed/libexec/zed-editor`.
