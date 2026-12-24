"""Scheduled tasks & multi-step agentic workflows package (Task 22A)."""

from .delivery import AutomationDeliveryService, send_desktop_notification
from .engine import AutomationWorkflowEngine
from .schedule import (
    DEFAULT_TIMEZONE,
    BootScheduleAction,
    CronSchedule,
    compute_boot_schedule_action,
    compute_next_run_at,
    parse_interval_seconds,
    render_step_prompt,
    validate_chain_acyclic,
    validate_schedule,
    validate_steps_dag,
    validate_timezone,
)
from .scheduler import AutomationScheduler
from .templates import get_automation_templates

__all__ = [
    "AutomationDeliveryService",
    "AutomationScheduler",
    "AutomationWorkflowEngine",
    "BootScheduleAction",
    "CronSchedule",
    "DEFAULT_TIMEZONE",
    "compute_boot_schedule_action",
    "compute_next_run_at",
    "get_automation_templates",
    "parse_interval_seconds",
    "render_step_prompt",
    "send_desktop_notification",
    "validate_chain_acyclic",
    "validate_schedule",
    "validate_steps_dag",
    "validate_timezone",
]
