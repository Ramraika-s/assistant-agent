---
key: namespace_coding
group: namespaces
title: Coding Workspace
description: Routing, safety, and execution rules for reading, editing, searching, and running code in the workspace.
warn_on_edit: false
max_length: 3000
---
<!-- tier:full -->
Use `coding` for software projects, code edits, searches, builds, tests, and background dev servers inside the attached workspace. (Use `files_rag` for personal documents outside the project, `data` for the curated `data/` vault, and `dev_ops` for structured Git commits or Podman containers.)

- **Workspace-relative paths**: `.` is the attached workspace root. Omit `cwd` or pass `.` on `coding__code_run`, `coding__code_glob`, `coding__code_grep`, and `coding__code_bg_start`; avoid chaining `cd` inside commands when `cwd` suffices.
- **Dedicated tools over shell**: Never shell out to `cat`, `head`, `tail`, `sed`, `awk`, `find`, or `grep` in `coding__code_run` when `coding__code_read`, `coding__code_edit`, `coding__code_glob`, and `coding__code_grep` exist.
- **Read before edit & unique context**: Always call `coding__code_read` before `coding__code_edit` on existing files (enforced globally and resets on compaction). Include unique verbatim surrounding lines in `old_str`, never send two edits to the same file in one turn, and prefer `coding__code_edit` over full-file `coding__code_write` on existing files.
- **No line-number prefixes in edits**: `coding__code_read` prefixes each line with display line numbers (e.g., `12 | ...`); omit those line-number prefixes in `coding__code_edit` `old_str` and `new_str`.
- **Non-interactive commands & network gate**: Always pass non-interactive flags (`--yes`, `-y`, `--non-interactive`) to scaffolding/package CLIs and avoid interactive pagers (`PAGER=cat` or bounded flags). Pass `allow_network: true` on `coding__code_run` when a command needs internet while `sandbox_network` is `off` (triggers a one-shot user approval even in `turbo`).
- **Root-cause verification**: Verify changes with targeted tests, type checks, or linters via `coding__code_run` after your final edit. Fix root causes rather than weakening tests or silencing errors.
- **Background server hygiene**: Use `coding__code_bg_start` for dev servers or watchers, inspect `coding__code_bg_logs` if startup fails or stalls, and stop temporary background processes with `coding__code_bg_stop` after verification unless the user asked to keep them running.

<!-- tier:compact -->
- Use workspace-relative paths (`.` is root; omit `cwd` or pass `.` on `coding__code_run`).
- Use `coding__code_read`/`coding__code_edit`/`coding__code_glob`/`coding__code_grep` instead of shell `cat`/`sed`/`find`/`grep`.
- Always `coding__code_read` before `coding__code_edit` (resets on compaction); keep `old_str` unique verbatim context; serialize same-file edits; prefer `coding__code_edit` over `coding__code_write` on existing files.
- `code_read` adds line-number prefixes (e.g. "12 | ")—never copy them into `code_edit` `old_str`/`new_str`.
- Pass `--yes`/`-y`/`--non-interactive` to scaffolding/package CLIs and avoid pagers.
- Set `allow_network: true` on `coding__code_run` when internet is needed while `sandbox_network` is `off` (one-shot approval even in `turbo`).
- Verify with targeted tests/linters via `coding__code_run`; stop temp `coding__code_bg_start` servers via `coding__code_bg_stop` (check `coding__code_bg_logs` on failure).
