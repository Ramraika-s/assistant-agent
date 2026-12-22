Developer guide for the `assistant-agent` root prompt library (Fedora Linux 45, KDE Plasma 6 Wayland). All prompt blocks under `prompts/` are discovered by `PromptRegistry` (with mtime hot-reload) and wrapped at render time by `render_prompt_blocks()` into `{key}` tags (`xml`), `## {title}` (`markdown`), or `{title}:` (`flat`).

## Division of Labor: Prompts vs. Tool Schemas

- **System prompts (`prompts/**/*.md`)** own identity, tone, security boundaries, cross-tool routing, mode transitions, failure recovery, and behavioral gotchas.
- **JSON tool schemas (`crates/assistant-code/src/mcp.rs` and Python MCP servers)** own parameter types, defaults, and single-tool mechanics. Do **not** duplicate `Available tools:` signature lists inside `prompts/namespaces/*.md`.

## Directory Groups

Prompts are organized into 4 groups (27 prompt files + this `README.md`):

- `core` (`prompts/core/*.md`): Always-on static system prefix (`persona`, `tool_guidance`, `security_guardrails`, `custom_instructions`). Must remain strictly KV-cache pure—zero timestamps, model names, reasoning effort, workspace paths, or session IDs.
- `modes` (`prompts/modes/*.md`): Dynamic coding-mode overlays (`mode_plan`, `mode_ask`, `mode_code`) injected in the dynamic suffix alongside `Runtime Context`.
- `workers` (`prompts/workers/*.md`): Dedicated prompts for `orchestrator_coordinator`, `subagent_worker`, `browser_subagent`, `compaction`, `commit_message`, `cloud_consultant`, `memory_summarizer`, and `vision_inspector`.
- `namespaces` (`prompts/namespaces/*.md`): Just-in-time behavioral micro-rules injected only when the matching tool namespace is active (`coding`, `fedora_sys`, `dev_ops`, `files_rag`, `browser`, `kde_wayland`, `web_search`, `google`, `github`, `data`, `vision`, `cloud`). Note: `subagent__delegate` exposes the first 10 via `connectors` and routes `vision`/`cloud` via `require_vision`/`prefer_cloud`.

## YAML Frontmatter Schema

Every prompt file (excluding this `README.md`) begins with exact YAML frontmatter:

```yaml
---
key: persona
group: core
title: Persona & Style
description: Core assistant identity, Fedora 45 / KDE Plasma 6 context, and response style.
warn_on_edit: false
max_length: 2000
---
```

- `key`: Must equal the filename stem for `core`, `modes`, and `workers`, and `namespace_{stem}` for `namespaces`.
- `group`: One of `core`, `modes`, `workers`, `namespaces`.
- `title`: Short display title shown in `/settings/prompts`.
- `description`: One-line summary displayed in `/settings/prompts`.
- `warn_on_edit`: When `true`, the Web UI requires confirmation before saving edits (e.g., `security_guardrails`).
- `max_length`: Hard character limit enforced per tier body in `/settings/prompts`.

## Tier Markers: `tier:full` vs `tier:compact`

Place tier markers on their own lines after frontmatter:

- `<!-- tier:full -->`: Used for 20B+ local models and cloud models.
- `<!-- tier:compact -->`: Ultra-terse flat imperatives for 4B-9B local models so the combined compact core stays well under 900 tokens.

`custom_instructions.md` omits `<!-- tier:compact -->` and ships with an empty default `<!-- tier:full -->` body reserved for user overrides.

## Authoring Rules

- Do **not** start any tier body with a top-level `# Title` or XML wrapper matching `key`; `render_prompt_blocks()` adds outer framing automatically.
- Avoid bare angle-bracket placeholder tokens in prose; use backticked `{placeholder}` or plain words. Literal markers such as `<<<UNTRUSTED_EXTERNAL_CONTENT ...>>>` must remain inside inline backticks.
- Reference only live registered tool names (`tools__activate`, `skills__load`, `coding__code_read`, etc.).
- Only `prompts/core/tool_guidance.md` may use the reserved runtime placeholder `{{tool_call_parallelism_rule}}`, which `prompts.py` substitutes based on the active model's `supports_parallel_tool_calls` flag.

## Web UI Overrides (`/settings/prompts`)

Users can inspect, preview (`GET /settings/prompts/preview?tier=full|compact&family=flat|markdown|xml`), edit, and reset every prompt block per tier in `/settings/prompts`. Overrides are stored in SQLite (`prompt_sections`) separately from these on-disk `.md` defaults, and resetting reverts immediately to the disk file.
