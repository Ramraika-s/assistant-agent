"""Starter automation & multi-step workflow templates (Task 22A)."""

from __future__ import annotations

from typing import Any


def get_automation_templates() -> list[dict[str, Any]]:
    """Return built-in read-only-safe starter templates for tasks and workflows."""
    return [
        {
            "id": "daily-workspace-git-digest",
            "name": "Daily Workspace Health & Git Digest",
            "description": (
                "Inspect git status, recent commits, and pending workspace issues each morning "
                "in read-only safe mode."
            ),
            "kind": "task",
            "schedule_type": "cron",
            "schedule_expr": "0 9 * * 1-5",
            "timezone": "Asia/Kolkata",
            "approval_policy": "read_only_safe",
            "default_coding_mode": "ask",
            "default_reasoning_effort": "medium",
            "steps": [
                {
                    "id": "digest",
                    "name": "Workspace Git Digest",
                    "prompt": (
                        "Run a read-only digest for {{automation.name}} at {{trigger.time}}. "
                        "Check git status, the last 5 commits, and summarize any modified or "
                        "untracked files and recommended next steps."
                    ),
                    "depends_on": [],
                    "on_error": "stop",
                    "max_retries": 0,
                }
            ],
        },
        {
            "id": "morning-tech-news-briefing",
            "name": "Morning Tech News Briefing",
            "description": (
                "Concise daily briefing highlighting Linux, AI tooling, and developer ecosystem "
                "topics to track."
            ),
            "kind": "task",
            "schedule_type": "cron",
            "schedule_expr": "30 8 * * *",
            "timezone": "Asia/Kolkata",
            "approval_policy": "read_only_safe",
            "default_coding_mode": "ask",
            "default_reasoning_effort": "low",
            "steps": [
                {
                    "id": "briefing",
                    "name": "Morning Briefing",
                    "prompt": (
                        "Prepare a concise morning tech briefing for {{trigger.time}} covering "
                        "key Fedora/Linux, local AI inference, and developer workflow themes "
                        "to check today. Keep it under 8 bullet points."
                    ),
                    "depends_on": [],
                    "on_error": "stop",
                    "max_retries": 1,
                }
            ],
        },
        {
            "id": "scheduled-lint-test-check",
            "name": "Scheduled Lint & Test Check",
            "description": (
                "Read-only repository health check inspecting test readiness and recent diffs."
            ),
            "kind": "task",
            "schedule_type": "interval",
            "schedule_expr": "86400",
            "timezone": "Asia/Kolkata",
            "approval_policy": "read_only_safe",
            "default_coding_mode": "ask",
            "default_reasoning_effort": "medium",
            "steps": [
                {
                    "id": "check",
                    "name": "Lint & Test Audit",
                    "prompt": (
                        "Perform a read-only audit of the workspace for {{automation.name}} "
                        "(trigger={{trigger.type}}, time={{trigger.time}}). Summarize any "
                        "dirty files, potential lint issues, and tests that should be run."
                    ),
                    "depends_on": [],
                    "on_error": "stop",
                    "max_retries": 0,
                }
            ],
        },
        {
            "id": "research-to-summary-workflow",
            "name": "Multi-Step Research -> Summary Workflow",
            "description": (
                "Runs two parallel research steps and merges their outputs into a single "
                "executive summary."
            ),
            "kind": "workflow",
            "schedule_type": "manual",
            "schedule_expr": None,
            "timezone": "Asia/Kolkata",
            "approval_policy": "read_only_safe",
            "default_coding_mode": "ask",
            "default_reasoning_effort": "high",
            "steps": [
                {
                    "id": "research_a",
                    "name": "Technical Findings",
                    "prompt": (
                        "Research the core technical architecture, constraints, and trade-offs "
                        "relevant to today's topic for {{automation.name}}."
                    ),
                    "depends_on": [],
                    "on_error": "continue",
                    "max_retries": 1,
                },
                {
                    "id": "research_b",
                    "name": "Risks & Next Actions",
                    "prompt": (
                        "Identify key operational risks, security invariants, and actionable "
                        "follow-ups for {{automation.name}}."
                    ),
                    "depends_on": [],
                    "on_error": "continue",
                    "max_retries": 1,
                },
                {
                    "id": "synthesize",
                    "name": "Executive Summary",
                    "prompt": (
                        "Combine the following two parallel reports into one crisp executive "
                        "summary with clear action items:\n\n"
                        "## Technical Findings\n{{steps.research_a.output}}\n\n"
                        "## Risks & Next Actions\n{{steps.research_b.output}}"
                    ),
                    "depends_on": ["research_a", "research_b"],
                    "on_error": "stop",
                    "max_retries": 0,
                },
            ],
        },
        {
            "id": "weekly-inbox-calendar-prep",
            "name": "Weekly Review & Planning Prep",
            "description": (
                "Sunday evening planning digest preparing priorities and checklists for the week."
            ),
            "kind": "task",
            "schedule_type": "cron",
            "schedule_expr": "0 19 * * 0",
            "timezone": "Asia/Kolkata",
            "approval_policy": "read_only_safe",
            "default_coding_mode": "ask",
            "default_reasoning_effort": "medium",
            "steps": [
                {
                    "id": "prep",
                    "name": "Weekly Plan",
                    "prompt": (
                        "Generate a structured weekly review and planning template for the week "
                        "starting after {{trigger.time}}. Keep sections concise and actionable."
                    ),
                    "depends_on": [],
                    "on_error": "stop",
                    "max_retries": 0,
                }
            ],
        },
    ]
