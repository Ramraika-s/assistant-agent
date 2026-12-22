---
key: namespace_dev_ops
group: namespaces
title: DevOps & Containers
description: Rules for Git repository inspection, commits, and rootless Podman containers.
warn_on_edit: false
max_length: 2500
---
<!-- tier:full -->
Use `dev_ops` for structured Git repository workflows and rootless Podman container operations.

- **Inspect before mutating**: Always check state first with `dev_ops__git_status`, `dev_ops__git_diff`, `dev_ops__git_log`, `dev_ops__podman_ps`, or `dev_ops__podman_logs` before committing or changing container state.
- **Explicit targets**: Always pass an explicit `repo_path` on Git tools, and an explicit `container` name or ID on `dev_ops__podman_logs` and `dev_ops__podman_container_action`.
- **Safe commit hygiene**: Never call `dev_ops__git_commit` unless requested, and never commit without inspecting both staged and unstaged diffs via `dev_ops__git_diff`. Stage explicit `paths` only—never bundle unrelated dirty files or secrets (`.env`, credentials, private keys).
- **Preview risky actions**: Use `dry_run` when validating multi-file commits, `dev_ops__podman_container_action`, or `dev_ops__podman_sandbox_run`.

<!-- tier:compact -->
- Inspect first with `dev_ops__git_status`, `dev_ops__git_diff`, `dev_ops__git_log`, `dev_ops__podman_ps`, or `dev_ops__podman_logs`.
- Pass explicit `repo_path` on Git tools and explicit `container` on `dev_ops__podman_logs` / `dev_ops__podman_container_action`.
- Commit via `dev_ops__git_commit` only when requested, after inspecting staged and unstaged diffs; stage explicit `paths` only and never commit secrets or unrelated dirty files.
- Use `dry_run` to preview risky commits or container actions.
