"""Unified typed async pub/sub EventBus for daemon global and session events."""

from __future__ import annotations

import asyncio
import logging
import threading
import uuid
from dataclasses import dataclass, field
from typing import Any, Literal

logger = logging.getLogger(__name__)

EventScope = Literal["global", "session", "both"]

# Events fanned out to global watchers (Web UI tabs, Telegram, IDE clients)
# as well as session-scoped subscribers when a session_id is attached.
GLOBAL_EVENT_TYPES: frozenset[str] = frozenset(
    {
        "session_created",
        "session_updated",
        "session_deleted",
        "run_started",
        "run_finished",
        "approval_required",
        "approval_resolved",
        "coding_pending_changes_updated",
        "session_changes_updated",
        "orchestrator_settings_updated",
        "automation_run_started",
        "automation_step_updated",
        "automation_run_finished",
        "automation_approval_needed",
    }
)

DEFAULT_MAX_QUEUE_SIZE = 256


@dataclass(frozen=True, slots=True)
class BusEvent:
    """Immutable event envelope carrying a monotonic daemon-wide event ID."""

    seq: int
    event_type: str
    payload: dict[str, Any]
    session_id: str | None = None

    def to_wire_dict(self) -> dict[str, Any]:
        """Serialize to the backwards-compatible WebSocket JSON wire format."""
        return {"type": self.event_type, "event_id": self.seq, **self.payload}


@dataclass(slots=True)
class Subscription:
    """Active subscriber handle backed by a bounded queue for slow-consumer isolation."""

    id: str
    queue: asyncio.Queue[BusEvent]
    global_events: bool = False
    session_ids: set[str] = field(default_factory=set)
    dropped_count: int = 0
    _bus: EventBus | None = field(default=None, repr=False)
    _closed: bool = field(default=False, repr=False)

    def attach_session(self, session_id: str) -> None:
        """Subscribe this handle to live events for session_id."""
        if self._closed or not session_id:
            return
        if self._bus is not None:
            self._bus._attach_session(self, session_id)
        else:
            self.session_ids.add(session_id)

    def detach_session(self, session_id: str) -> None:
        """Unsubscribe this handle from live events for session_id."""
        if self._bus is not None:
            self._bus._detach_session(self, session_id)
        else:
            self.session_ids.discard(session_id)

    def close(self) -> None:
        """Unsubscribe cleanly from all channels and drop queued references."""
        if self._closed:
            return
        self._closed = True
        if self._bus is not None:
            self._bus.unsubscribe(self)

    def __enter__(self) -> Subscription:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


class EventBus:
    """Single in-process typed pub/sub bus with zero-duplicate per-subscriber dispatch.

    Invariants:
    - Every published event receives a strictly monotonic integer ``event_id``.
    - A subscriber matching both global and session scopes for the same event
      receives that event **at most once**.
    - ``publish()`` is non-blocking: slow consumers whose bounded queues are full
      drop only their own event (counted on ``Subscription.dropped_count``) and
      never block publishers or healthy subscribers.
    """

    def __init__(self, *, default_max_queue_size: int = DEFAULT_MAX_QUEUE_SIZE) -> None:
        self._default_max_queue_size = max(1, int(default_max_queue_size))
        self._lock = threading.Lock()
        self._seq = 0
        self._global_subs: dict[str, Subscription] = {}
        self._session_subs: dict[str, dict[str, Subscription]] = {}
        self._all_subs: dict[str, Subscription] = {}

    @property
    def subscriber_count(self) -> int:
        """Return the number of active subscriptions."""
        with self._lock:
            return len(self._all_subs)

    def subscribe(
        self,
        *,
        global_events: bool = False,
        session_ids: set[str] | frozenset[str] | None = None,
        max_queue_size: int | None = None,
    ) -> Subscription:
        """Register a new subscriber for global and/or session-scoped events."""
        qsize = (
            max(1, int(max_queue_size))
            if max_queue_size is not None
            else (self._default_max_queue_size)
        )
        initial_sessions = {sid for sid in (session_ids or ()) if isinstance(sid, str) and sid}
        sub = Subscription(
            id=uuid.uuid4().hex,
            queue=asyncio.Queue(maxsize=qsize),
            global_events=bool(global_events),
            session_ids=initial_sessions,
            _bus=self,
        )
        with self._lock:
            self._all_subs[sub.id] = sub
            if sub.global_events:
                self._global_subs[sub.id] = sub
            for sid in sub.session_ids:
                self._session_subs.setdefault(sid, {})[sub.id] = sub
        return sub

    def _attach_session(self, sub: Subscription, session_id: str) -> None:
        with self._lock:
            if sub._closed or sub.id not in self._all_subs:
                return
            sub.session_ids.add(session_id)
            self._session_subs.setdefault(session_id, {})[sub.id] = sub

    def _detach_session(self, sub: Subscription, session_id: str) -> None:
        with self._lock:
            sub.session_ids.discard(session_id)
            bucket = self._session_subs.get(session_id)
            if bucket is not None:
                bucket.pop(sub.id, None)
                if not bucket:
                    self._session_subs.pop(session_id, None)

    def unsubscribe(self, sub: Subscription) -> None:
        """Remove a subscriber from global and all session channels."""
        sub._closed = True
        with self._lock:
            self._all_subs.pop(sub.id, None)
            self._global_subs.pop(sub.id, None)
            for sid in list(sub.session_ids):
                bucket = self._session_subs.get(sid)
                if bucket is not None:
                    bucket.pop(sub.id, None)
                    if not bucket:
                        self._session_subs.pop(sid, None)
            sub.session_ids.clear()

    def publish(
        self,
        event_type: str,
        payload: dict[str, Any] | None = None,
        *,
        session_id: str | None = None,
        scope: EventScope | None = None,
        exclude_ids: set[str] | frozenset[str] | None = None,
    ) -> BusEvent:
        """Publish an event non-blockingly to matching subscribers without duplicates.

        When ``scope`` is omitted, events in ``GLOBAL_EVENT_TYPES`` fan out to
        ``"both"`` (when ``session_id`` is present) or ``"global"``; all other
        events fan out to ``"session"``.
        """
        data = dict(payload) if payload is not None else {}
        resolved_sid = (
            session_id
            if session_id is not None
            else (data.get("session_id") if isinstance(data.get("session_id"), str) else None)
        )
        if scope is None:
            if event_type in GLOBAL_EVENT_TYPES:
                effective_scope: EventScope = "both" if resolved_sid else "global"
            else:
                effective_scope = "session"
        else:
            effective_scope = scope

        with self._lock:
            self._seq += 1
            event = BusEvent(
                seq=self._seq,
                event_type=event_type,
                payload=data,
                session_id=resolved_sid,
            )
            targets: dict[str, Subscription] = {}
            if effective_scope in {"global", "both"}:
                targets.update(self._global_subs)
            if effective_scope in {"session", "both"} and resolved_sid:
                bucket = self._session_subs.get(resolved_sid)
                if bucket:
                    targets.update(bucket)
            if exclude_ids:
                for eid in exclude_ids:
                    targets.pop(eid, None)
            target_list = list(targets.values())

        for sub in target_list:
            if sub._closed:
                continue
            try:
                sub.queue.put_nowait(event)
            except asyncio.QueueFull:
                sub.dropped_count += 1
                if sub.dropped_count == 1 or sub.dropped_count % 100 == 0:
                    logger.warning(
                        "EventBus dropped event_type=%s event_id=%d for slow subscriber=%s "
                        "(dropped_total=%d)",
                        event_type,
                        event.seq,
                        sub.id[:8],
                        sub.dropped_count,
                    )
        return event
