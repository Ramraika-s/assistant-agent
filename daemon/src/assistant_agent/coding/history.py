"""Thin coding command history facade backed by SQLite coding_command_history."""

from __future__ import annotations

from assistant_agent.storage.db import CodingCommandHistoryRecord, Database


class CodingCommandHistoryStore:
    """CRUD wrapper over Database coding_command_history helpers."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def record(
        self,
        *,
        command: str,
        cwd: str,
        exit_code: int,
        duration_ms: int,
        decision: str,
        sandboxed: bool = True,
    ) -> CodingCommandHistoryRecord:
        return self._db.record_coding_command(
            command=command,
            cwd=cwd,
            exit_code=exit_code,
            duration_ms=duration_ms,
            decision=decision,
            sandboxed=sandboxed,
        )

    def list_recent(self, limit: int = 100) -> list[CodingCommandHistoryRecord]:
        return self._db.list_coding_command_history(limit=limit)

    def clear(self) -> int:
        return self._db.clear_coding_command_history()


__all__ = ["CodingCommandHistoryRecord", "CodingCommandHistoryStore"]
