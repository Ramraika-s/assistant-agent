# Local Skills (`skills/`)

This directory holds hot-reloadable agent skills in the `agentskills.io`-compatible `skills/<slug>/SKILL.md` format.

## Folder Structure

```text
skills/
├── README.md
└── <slug>/
    ├── SKILL.md            # Required: YAML frontmatter + Markdown instructions
    ├── references/         # Optional: read-only docs loaded via skills.read_resource
    ├── assets/             # Optional: listed read-only
    └── scripts/            # Optional: listed read-only (never auto-executed)
```

## Naming Rules
- `<slug>` must be lowercase kebab-case matching `^[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?$` with no consecutive hyphens (`--`).
- Any folder added, edited, or removed here is picked up automatically on the next turn in both existing and new chats (no daemon restart required).

## Example `SKILL.md`

```markdown
---
name: my-skill
description: Short 1-line summary of when the assistant should load this skill.
tags:
  - workflow
enabled: true
argument_hint: "<optional hint>"
---

# My Skill

Step-by-step instructions for the assistant. All write or privileged actions still pass through the deterministic PolicyEngine approval gates.
```
