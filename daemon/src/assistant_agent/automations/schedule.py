"""Zero-dependency timezone-aware cron/interval/once scheduler math, DAG & template helpers."""

from __future__ import annotations

import calendar
import re
import time
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DEFAULT_TIMEZONE = "Asia/Kolkata"
MIN_INTERVAL_SECONDS = 60
MAX_INTERVAL_SECONDS = 365 * 86400
_INTERVAL_RE = re.compile(r"^\s*(\d+)\s*([smhdSMHD]?)\s*$")
_INTERVAL_UNITS: dict[str, int] = {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400}
_STEP_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_TEMPLATE_VAR_RE = re.compile(r"\{\{\s*([A-Za-z0-9_.-]+)\s*\}\}")


def validate_timezone(tz_name: str | None) -> ZoneInfo:
    """Validate an IANA timezone name and return its ZoneInfo instance."""
    cleaned = (tz_name or DEFAULT_TIMEZONE).strip() or DEFAULT_TIMEZONE
    try:
        return ZoneInfo(cleaned)
    except (ZoneInfoNotFoundError, KeyError, ValueError) as exc:
        raise ValueError(f"Invalid timezone: {cleaned!r}") from exc


def parse_interval_seconds(expr: str) -> int:
    """Parse an interval expression ('300', '15m', '2h', '1d') into bounded integer seconds."""
    if not isinstance(expr, str) or not expr.strip():
        raise ValueError("interval schedule_expr must not be empty")
    match = _INTERVAL_RE.match(expr)
    if match is None:
        raise ValueError(
            f"Invalid interval expression {expr!r}; expected integer seconds or suffix s/m/h/d"
        )
    value = int(match.group(1))
    unit = match.group(2).lower()
    seconds = value * _INTERVAL_UNITS[unit]
    if seconds < MIN_INTERVAL_SECONDS:
        raise ValueError(
            f"Interval must be at least {MIN_INTERVAL_SECONDS} seconds (got {seconds}s)"
        )
    if seconds > MAX_INTERVAL_SECONDS:
        raise ValueError(
            f"Interval must not exceed {MAX_INTERVAL_SECONDS} seconds (got {seconds}s)"
        )
    return seconds


def parse_once_epoch(expr: str, timezone_name: str = DEFAULT_TIMEZONE) -> float:
    """Parse an ISO-8601 datetime string into UTC epoch seconds (naive interpreted in tz)."""
    if not isinstance(expr, str) or not expr.strip():
        raise ValueError("once schedule_expr must be an ISO-8601 datetime string")
    raw = expr.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError as exc:
        raise ValueError(f"Invalid ISO-8601 datetime {expr!r}") from exc
    tz = validate_timezone(timezone_name)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz)
    return dt.astimezone(UTC).timestamp()


def _parse_cron_field(
    field: str,
    *,
    min_val: int,
    max_val: int,
    is_dow: bool = False,
) -> tuple[frozenset[int], bool]:
    """Parse a single 5-field cron component into (allowed_values, is_wildcard)."""
    cleaned = field.strip()
    if not cleaned:
        raise ValueError("Empty cron field")
    is_wildcard = cleaned == "*"
    values: set[int] = set()
    for part in cleaned.split(","):
        token = part.strip()
        if not token:
            raise ValueError(f"Empty token in cron field {field!r}")
        if "/" in token:
            pieces = token.split("/")
            if len(pieces) != 2 or not pieces[1].isdigit():
                raise ValueError(f"Invalid step in cron token {token!r}")
            step = int(pieces[1])
            if step <= 0:
                raise ValueError(f"Cron step must be >= 1 in {token!r}")
            base = pieces[0]
            if base == "*":
                start, end = min_val, max_val
            elif "-" in base:
                lo_s, hi_s = base.split("-", 1)
                if not (lo_s.isdigit() and hi_s.isdigit()):
                    raise ValueError(f"Invalid range in cron token {token!r}")
                start, end = int(lo_s), int(hi_s)
            elif base.isdigit():
                start, end = int(base), max_val
            else:
                raise ValueError(f"Invalid base in cron token {token!r}")
        elif token == "*":
            start, end, step = min_val, max_val, 1
        elif "-" in token:
            pieces = token.split("-")
            if len(pieces) != 2 or not (pieces[0].isdigit() and pieces[1].isdigit()):
                raise ValueError(f"Invalid range in cron token {token!r}")
            start, end, step = int(pieces[0]), int(pieces[1]), 1
        elif token.isdigit():
            val = int(token)
            start, end, step = val, val, 1
        else:
            raise ValueError(f"Invalid cron token {token!r}")

        upper_limit = 7 if is_dow else max_val
        if start < min_val or end > upper_limit or start > end:
            raise ValueError(
                f"Cron value out of range [{min_val}..{upper_limit}] in token {token!r}"
            )
        for v in range(start, end + 1, step):
            values.add(0 if (is_dow and v == 7) else v)

    if not values:
        raise ValueError(f"Cron field {field!r} matched no values")
    return frozenset(values), is_wildcard


class CronSchedule:
    """Standard 5-field cron schedule (minute hour dom month dow) with ZoneInfo support."""

    def __init__(self, expr: str) -> None:
        if not isinstance(expr, str) or not expr.strip():
            raise ValueError("cron schedule_expr must not be empty")
        parts = expr.strip().split()
        if len(parts) != 5:
            raise ValueError(
                f"Invalid cron expression {expr!r}; expected 5 fields "
                "(minute hour day_of_month month day_of_week)"
            )
        self.expr = " ".join(parts)
        self.minutes, _ = _parse_cron_field(parts[0], min_val=0, max_val=59)
        self.hours, _ = _parse_cron_field(parts[1], min_val=0, max_val=23)
        self.doms, self.dom_wildcard = _parse_cron_field(parts[2], min_val=1, max_val=31)
        self.months, _ = _parse_cron_field(parts[3], min_val=1, max_val=12)
        self.dows, self.dow_wildcard = _parse_cron_field(
            parts[4], min_val=0, max_val=6, is_dow=True
        )

    def _day_matches(self, dt: datetime) -> bool:
        dom_match = dt.day in self.doms
        # Python weekday(): Monday=0..Sunday=6 -> cron dow: Sunday=0, Monday=1..Saturday=6
        cron_dow = (dt.weekday() + 1) % 7
        dow_match = cron_dow in self.dows
        if self.dom_wildcard and self.dow_wildcard:
            return True
        if self.dom_wildcard:
            return dow_match
        if self.dow_wildcard:
            return dom_match
        # Vixie cron semantics: when both dom and dow are restricted, either matches.
        return dom_match or dow_match

    def next_after(self, after_ts: float, tz: ZoneInfo) -> float:
        """Compute the next UTC epoch timestamp strictly greater than after_ts in timezone tz."""
        base_local = datetime.fromtimestamp(after_ts, tz=UTC).astimezone(tz)
        candidate = base_local.replace(second=0, microsecond=0) + timedelta(minutes=1)
        max_year = candidate.year + 4

        while candidate.year <= max_year:
            if candidate.month not in self.months:
                next_month = candidate.month + 1
                next_year = candidate.year
                if next_month > 12:
                    next_month = 1
                    next_year += 1
                candidate = datetime(next_year, next_month, 1, 0, 0, tzinfo=tz)
                continue

            if not self._day_matches(candidate):
                last_day = calendar.monthrange(candidate.year, candidate.month)[1]
                if candidate.day < last_day:
                    candidate = datetime(
                        candidate.year, candidate.month, candidate.day + 1, 0, 0, tzinfo=tz
                    )
                else:
                    next_month = candidate.month + 1
                    next_year = candidate.year
                    if next_month > 12:
                        next_month = 1
                        next_year += 1
                    candidate = datetime(next_year, next_month, 1, 0, 0, tzinfo=tz)
                continue

            if candidate.hour not in self.hours:
                nxt = sorted(h for h in self.hours if h > candidate.hour)
                if nxt:
                    candidate = candidate.replace(hour=nxt[0], minute=0, second=0, microsecond=0)
                else:
                    next_day = candidate.date() + timedelta(days=1)
                    candidate = datetime(
                        next_day.year, next_day.month, next_day.day, 0, 0, tzinfo=tz
                    )
                continue

            if candidate.minute not in self.minutes:
                nxt_m = sorted(m for m in self.minutes if m > candidate.minute)
                if nxt_m:
                    candidate = candidate.replace(minute=nxt_m[0], second=0, microsecond=0)
                else:
                    next_dt = candidate.replace(minute=0, second=0, microsecond=0) + timedelta(
                        hours=1
                    )
                    candidate = datetime(
                        next_dt.year,
                        next_dt.month,
                        next_dt.day,
                        next_dt.hour,
                        next_dt.minute,
                        tzinfo=tz,
                    )
                continue

            utc_ts = candidate.astimezone(UTC).timestamp()
            if utc_ts > after_ts:
                return utc_ts
            # Edge case around DST fall-back repeated wall clock hour
            candidate = (
                datetime.fromtimestamp(after_ts + 60.0, tz=UTC)
                .astimezone(tz)
                .replace(second=0, microsecond=0)
            )

        raise ValueError(f"Could not find next run within 4 years for cron {self.expr!r}")


def validate_schedule(
    schedule_type: str,
    schedule_expr: str | None,
    timezone_name: str = DEFAULT_TIMEZONE,
) -> str | None:
    """Validate schedule type, expression, and timezone; return normalized schedule_expr."""
    validate_timezone(timezone_name)
    if schedule_type == "manual":
        return None
    if schedule_type == "once":
        if not schedule_expr or not schedule_expr.strip():
            raise ValueError("once schedule requires schedule_expr (ISO-8601 datetime)")
        parse_once_epoch(schedule_expr, timezone_name)
        return schedule_expr.strip()
    if schedule_type == "interval":
        if not schedule_expr or not schedule_expr.strip():
            raise ValueError("interval schedule requires schedule_expr (e.g. '300', '15m', '1h')")
        seconds = parse_interval_seconds(schedule_expr)
        return str(seconds)
    if schedule_type == "cron":
        if not schedule_expr or not schedule_expr.strip():
            raise ValueError("cron schedule requires a 5-field schedule_expr")
        return CronSchedule(schedule_expr).expr
    raise ValueError(f"Unsupported schedule_type: {schedule_type!r}")


def compute_next_run_at(
    schedule_type: str,
    schedule_expr: str | None,
    timezone_name: str = DEFAULT_TIMEZONE,
    *,
    after_ts: float | None = None,
) -> float | None:
    """Compute the next UTC epoch run timestamp strictly after after_ts, or None."""
    base = time.time() if after_ts is None else float(after_ts)
    tz = validate_timezone(timezone_name)
    if schedule_type == "manual":
        return None
    if schedule_type == "once":
        if not schedule_expr:
            return None
        target = parse_once_epoch(schedule_expr, timezone_name)
        return target if target > base else None
    if schedule_type == "interval":
        if not schedule_expr:
            return None
        seconds = parse_interval_seconds(schedule_expr)
        return base + float(seconds)
    if schedule_type == "cron":
        if not schedule_expr:
            return None
        return CronSchedule(schedule_expr).next_after(base, tz)
    raise ValueError(f"Unsupported schedule_type: {schedule_type!r}")


@dataclass(frozen=True, slots=True)
class BootScheduleAction:
    """Result of reconciling a persisted automation's schedule on daemon startup."""

    should_run_catch_up: bool
    next_run_at: float | None


def compute_boot_schedule_action(automation: Any, now_ts: float) -> BootScheduleAction:
    """Reconcile missed schedules on daemon boot with optional single coalesced catch-up."""
    enabled = bool(getattr(automation, "enabled", False))
    schedule_type = str(getattr(automation, "schedule_type", "manual"))
    schedule_expr = getattr(automation, "schedule_expr", None)
    timezone_name = str(getattr(automation, "timezone", DEFAULT_TIMEZONE) or DEFAULT_TIMEZONE)
    catch_up_missed = bool(getattr(automation, "catch_up_missed", False))
    stored_next = getattr(automation, "next_run_at", None)

    if not enabled or schedule_type == "manual":
        return BootScheduleAction(should_run_catch_up=False, next_run_at=None)

    if stored_next is None:
        return BootScheduleAction(
            should_run_catch_up=False,
            next_run_at=compute_next_run_at(
                schedule_type, schedule_expr, timezone_name, after_ts=now_ts
            ),
        )

    due_ts = float(stored_next)
    if due_ts > now_ts:
        return BootScheduleAction(should_run_catch_up=False, next_run_at=due_ts)

    # Missed occurrence(s) detected (due_ts <= now_ts): advance strictly past now_ts.
    advanced_next = (
        None
        if schedule_type == "once"
        else compute_next_run_at(schedule_type, schedule_expr, timezone_name, after_ts=now_ts)
    )
    return BootScheduleAction(
        should_run_catch_up=catch_up_missed,
        next_run_at=advanced_next,
    )


def validate_steps_dag(steps: list[dict[str, Any]]) -> None:
    """Validate non-empty steps, unique IDs, existing depends_on references, and DAG acyclicity."""
    if not isinstance(steps, list) or not steps:
        raise ValueError("steps must be a non-empty list")

    ids: set[str] = set()
    for idx, step in enumerate(steps):
        if not isinstance(step, dict):
            raise ValueError(f"step[{idx}] must be an object")
        raw_id = step.get("id")
        if not isinstance(raw_id, str) or not _STEP_ID_RE.fullmatch(raw_id.strip()):
            raise ValueError(f"step[{idx}].id {raw_id!r} must match {_STEP_ID_RE.pattern}")
        sid = raw_id.strip()
        if sid in ids:
            raise ValueError(f"Duplicate step id: {sid!r}")
        ids.add(sid)

    adj: dict[str, list[str]] = {}
    for step in steps:
        sid = str(step["id"]).strip()
        deps = step.get("depends_on") or []
        if not isinstance(deps, list):
            raise ValueError(f"step {sid!r} depends_on must be a list")
        cleaned_deps: list[str] = []
        for dep in deps:
            if not isinstance(dep, str) or dep.strip() not in ids:
                raise ValueError(f"step {sid!r} references unknown dependency {dep!r}")
            dep_id = dep.strip()
            if dep_id == sid:
                raise ValueError(f"step {sid!r} cannot depend on itself")
            if dep_id not in cleaned_deps:
                cleaned_deps.append(dep_id)
        adj[sid] = cleaned_deps

    # 3-color DFS cycle detection: 0=unvisited, 1=visiting, 2=done
    state: dict[str, int] = {sid: 0 for sid in ids}

    def _visit(node: str) -> None:
        state[node] = 1
        for dep in adj[node]:
            if state[dep] == 1:
                raise ValueError(f"Cycle detected in workflow steps involving {node!r} -> {dep!r}")
            if state[dep] == 0:
                _visit(dep)
        state[node] = 2

    for sid in sorted(ids):
        if state[sid] == 0:
            _visit(sid)


def validate_chain_acyclic(
    source_id: str | None,
    target_id: str | None,
    existing_links: Mapping[str, str | None],
) -> None:
    """Validate that linking source_id -> target_id exists and introduces no chain cycle."""
    if not target_id:
        return
    if target_id not in existing_links:
        raise ValueError(f"Chained automation not found: {target_id!r}")
    if source_id is not None and source_id == target_id:
        raise ValueError("An automation cannot chain to itself")

    links = dict(existing_links)
    if source_id is not None:
        links[source_id] = target_id

    visited: set[str] = set()
    curr: str | None = target_id
    if source_id is not None:
        visited.add(source_id)
    while curr is not None:
        if curr in visited:
            raise ValueError(
                f"Cycle detected in on_complete_automation_id chain involving {curr!r}"
            )
        visited.add(curr)
        curr = links.get(curr)


def render_step_prompt(
    template: str,
    *,
    automation_name: str,
    trigger_type: str,
    trigger_time_iso: str,
    step_outputs: Mapping[str, str],
    upstream_summary: str = "",
) -> str:
    """Safe regex-only substitution for automation step templates (no eval/exec/Jinja)."""

    def _replace(match: re.Match[str]) -> str:
        key = match.group(1)
        if key == "automation.name":
            return automation_name
        if key == "trigger.time":
            return trigger_time_iso
        if key == "trigger.type":
            return trigger_type
        if key == "trigger.upstream_summary":
            return upstream_summary
        if key.startswith("steps.") and key.endswith(".output"):
            step_id = key[len("steps.") : -len(".output")]
            if step_id in step_outputs:
                return step_outputs[step_id]
        return match.group(0)

    return _TEMPLATE_VAR_RE.sub(_replace, template)
