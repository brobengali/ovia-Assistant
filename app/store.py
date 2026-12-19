from __future__ import annotations

import copy
import json
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any

IST = timezone(timedelta(hours=5, minutes=30))


class ToolError(Exception):
    """Domain error mapped directly to the API error envelope."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(message)


def parse_iso_datetime(value: str) -> datetime:
    """Parse an ISO-8601 datetime string (including 'Z') into an aware datetime in IST."""
    normalized = value.strip()
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    dt = datetime.fromisoformat(normalized)
    if dt.tzinfo is None:
        raise ValueError("Datetime must include a timezone offset (e.g. +05:30 or Z).")
    return dt.astimezone(IST)


class DataStore:
    """In-memory store loaded from data/*.json with resettable state and action logging."""

    def __init__(self, data_dir: Path | None = None, log_path: Path | None = None) -> None:
        root = Path(__file__).resolve().parent.parent
        self.data_dir = data_dir or (root / "data")
        self.log_path = log_path or (root / "actions_log.jsonl")
        self._load_raw()
        self.reset()

    def _load_raw(self) -> None:
        def load(name: str) -> Any:
            with (self.data_dir / name).open("r", encoding="utf-8") as f:
                return json.load(f)

        self._raw_meta = load("meta.json")
        self._raw_students = load("students.json")
        self._raw_parents = load("parents.json")
        self._raw_coaches = load("coaches.json")
        self._raw_roadmaps = load("roadmaps.json")
        self._raw_sessions = load("sessions.json")
        self._raw_progress_logs = load("progress_logs.json")
        self._raw_faqs = load("faqs.json")

    def reset(self) -> None:
        """Restore original dataset state and clear the action log."""
        self.now: datetime = parse_iso_datetime(self._raw_meta["now"])
        self.students: dict[str, dict[str, Any]] = {
            s["student_id"]: copy.deepcopy(s) for s in self._raw_students
        }
        self.parents: dict[str, dict[str, Any]] = {
            p["parent_id"]: copy.deepcopy(p) for p in self._raw_parents
        }
        self.coaches: dict[str, dict[str, Any]] = {
            c["coach_id"]: copy.deepcopy(c) for c in self._raw_coaches
        }
        self.roadmaps: dict[str, dict[str, Any]] = {
            r["student_id"]: copy.deepcopy(r) for r in self._raw_roadmaps
        }
        self.sessions: dict[str, dict[str, Any]] = {
            s["session_id"]: copy.deepcopy(s) for s in self._raw_sessions
        }
        self.progress_logs: list[dict[str, Any]] = copy.deepcopy(self._raw_progress_logs)
        self.faqs: list[dict[str, Any]] = copy.deepcopy(self._raw_faqs)

        self.task_counter = 0
        self.feedback_counter = 0
        self.reschedule_counts: dict[tuple[str, int, int], int] = {}

        if self.log_path.exists():
            self.log_path.unlink()

    def append_action_log(self, entry: dict[str, Any]) -> None:
        """Append a single JSONL record for a committed action."""
        with self.log_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")

    def next_task_id(self) -> str:
        self.task_counter += 1
        return f"T-{self.task_counter:04d}"

    def next_feedback_id(self) -> str:
        self.feedback_counter += 1
        return f"FB-{self.feedback_counter:04d}"
