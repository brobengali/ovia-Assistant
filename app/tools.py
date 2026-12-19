from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from typing import Any, Callable

from app.auth import authorize_student, get_allowed_student_ids, validate_caller
from app.store import DataStore, ToolError, parse_iso_datetime

STOPWORDS = {
    "a", "an", "the", "is", "are", "was", "were", "be", "been", "do", "does",
    "did", "can", "could", "will", "would", "should", "how", "what", "when",
    "where", "who", "which", "why", "i", "me", "my", "we", "our", "you", "your",
    "to", "of", "in", "on", "at", "for", "from", "with", "about", "there", "if",
}


def _normalize_token(word: str) -> str:
    w = word.lower()
    for suffix, repl in (
        ("rescheduling", "reschedule"),
        ("scheduling", "schedule"),
        ("cancelling", "cancel"),
        ("pausing", "pause"),
        ("ing", ""),
        ("ies", "y"),
        ("es", ""),
        ("s", ""),
    ):
        if len(w) > len(suffix) + 2 and w.endswith(suffix):
            return w[: -len(suffix)] + repl
    return w


def _tokenize(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9]+", text.lower())
    return {_normalize_token(w) for w in words if w not in STOPWORDS}


def _format_session(s: dict[str, Any]) -> dict[str, Any]:
    start_dt = parse_iso_datetime(s["start"])
    return {
        "session_id": s["session_id"],
        "student_id": s["student_id"],
        "type": s["type"],
        "mentor_name": s["mentor_name"],
        "start": start_dt.isoformat(),
        "duration_min": s["duration_min"],
        "status": s["status"],
        "summary": s.get("summary_for_family") or None,
    }


def _require_non_empty_str(args: dict[str, Any], key: str) -> str:
    val = args.get(key)
    if not isinstance(val, str) or not val.strip():
        raise ToolError("invalid_request", f"'{key}' must be a non-empty string.")
    return val.strip()


def list_students(store: DataStore, caller_id: str, role: str, args: dict[str, Any]) -> dict[str, Any]:
    allowed_ids = get_allowed_student_ids(store, caller_id, role)
    name_filter = args.get("name")
    if name_filter is not None and not isinstance(name_filter, str):
        raise ToolError("invalid_request", "'name' must be a string when provided.")
    needle = name_filter.strip().lower() if name_filter else ""

    results = []
    for sid in sorted(allowed_ids):
        s = store.students.get(sid)
        if s is None:
            continue
        clean_name = s["name"].strip()
        if needle and needle not in clean_name.lower():
            continue
        results.append(
            {
                "student_id": s["student_id"],
                "name": clean_name,
                "grade": s["grade"],
                "coach_id": s["coach_id"],
                "status": s["status"],
            }
        )
    return {"students": results}


def get_roadmap(store: DataStore, caller_id: str, role: str, args: dict[str, Any]) -> dict[str, Any]:
    student_id = _require_non_empty_str(args, "student_id")
    authorize_student(store, caller_id, role, student_id)

    roadmap = store.roadmaps.get(student_id)
    if roadmap is None:
        raise ToolError("not_found", f"No roadmap has been created for student '{student_id}' yet.")
    return roadmap


def list_sessions(store: DataStore, caller_id: str, role: str, args: dict[str, Any]) -> dict[str, Any]:
    student_id = _require_non_empty_str(args, "student_id")
    authorize_student(store, caller_id, role, student_id)

    status_filter = args.get("status")
    if status_filter is not None and status_filter not in ("upcoming", "past"):
        raise ToolError("invalid_request", "'status' must be 'upcoming', 'past', or omitted.")

    matched: list[tuple[datetime, dict[str, Any]]] = []
    for s in store.sessions.values():
        if s["student_id"] != student_id:
            continue
        start_dt = parse_iso_datetime(s["start"])
        if status_filter == "upcoming":
            if s["status"] == "cancelled" or start_dt < store.now:
                continue
        elif status_filter == "past":
            if s["status"] == "cancelled" or start_dt >= store.now:
                continue
        matched.append((start_dt, _format_session(s)))

    matched.sort(key=lambda item: (item[0], item[1]["session_id"]))
    return {"sessions": [item[1] for item in matched]}


def _parse_date(val: Any, field_name: str) -> date | None:
    if val is None:
        return None
    if not isinstance(val, str) or not val.strip():
        raise ToolError("invalid_request", f"'{field_name}' must be a YYYY-MM-DD date string.")
    try:
        return datetime.strptime(val.strip(), "%Y-%m-%d").date()
    except ValueError as exc:
        raise ToolError("invalid_request", f"'{field_name}' must be in YYYY-MM-DD format.") from exc


def get_progress(store: DataStore, caller_id: str, role: str, args: dict[str, Any]) -> dict[str, Any]:
    student_id = _require_non_empty_str(args, "student_id")
    authorize_student(store, caller_id, role, student_id)

    from_date = _parse_date(args.get("from"), "from")
    to_date = _parse_date(args.get("to"), "to")
    if from_date and to_date and from_date > to_date:
        raise ToolError("invalid_request", "'from' date cannot be after 'to' date.")

    entries = []
    for entry in store.progress_logs:
        if entry["student_id"] != student_id:
            continue
        entry_date = datetime.strptime(entry["date"], "%Y-%m-%d").date()
        if from_date and entry_date < from_date:
            continue
        if to_date and entry_date > to_date:
            continue
        entries.append(
            {
                "log_id": entry["log_id"],
                "student_id": entry["student_id"],
                "date": entry["date"],
                "text": entry["text"],
            }
        )

    entries.sort(key=lambda e: (e["date"], e["log_id"]))
    return {"entries": entries}


def search_faqs(store: DataStore, caller_id: str, role: str, args: dict[str, Any]) -> dict[str, Any]:
    validate_caller(store, caller_id, role)
    query = _require_non_empty_str(args, "query")
    q_tokens = _tokenize(query)
    q_lower = query.lower()

    # Filter by audience and deduplicate superseded questions (keep newest updated_at).
    latest_by_question: dict[str, dict[str, Any]] = {}
    for faq in store.faqs:
        if faq.get("audience") == "internal" and role != "coach":
            continue
        key = faq["question"].strip().lower()
        existing = latest_by_question.get(key)
        if existing is None or faq["updated_at"] > existing["updated_at"]:
            latest_by_question[key] = faq

    scored: list[tuple[int, str, dict[str, Any]]] = []
    for faq in latest_by_question.values():
        question_tokens = _tokenize(faq["question"])
        answer_tokens = _tokenize(faq["answer"])
        cat_tokens = _tokenize(faq.get("category", ""))

        score = (
            2 * len(q_tokens & question_tokens)
            + len(q_tokens & answer_tokens)
            + len(q_tokens & cat_tokens)
        )
        if q_lower in faq["question"].lower():
            score += 3
        elif q_lower in faq["answer"].lower():
            score += 1

        if score > 0:
            scored.append(
                (
                    score,
                    faq["updated_at"],
                    {
                        "faq_id": faq["faq_id"],
                        "question": faq["question"],
                        "answer": faq["answer"],
                        "updated_at": faq["updated_at"],
                    },
                )
            )

    scored.sort(key=lambda item: (-item[0], item[1]), reverse=False)
    # Sort properly: highest score first, then newest updated_at first
    scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return {"results": [item[2] for item in scored]}


def _is_winter_break(dt: datetime) -> bool:
    return (dt.month == 12 and dt.day >= 30) or (dt.month == 1 and dt.day <= 3)


def _overlaps(a_start: datetime, a_dur: int, b_start: datetime, b_dur: int) -> bool:
    a_end = a_start + timedelta(minutes=a_dur)
    b_end = b_start + timedelta(minutes=b_dur)
    return a_start < b_end and b_start < a_end


def reschedule_session(store: DataStore, caller_id: str, role: str, args: dict[str, Any]) -> dict[str, Any]:
    session_id = _require_non_empty_str(args, "session_id")
    new_dt_raw = _require_non_empty_str(args, "new_datetime")

    validate_caller(store, caller_id, role)
    session = store.sessions.get(session_id)
    if session is None:
        raise ToolError("not_found", f"Session '{session_id}' was not found.")

    student = authorize_student(store, caller_id, role, session["student_id"])
    if student["status"] != "active":
        raise ToolError("invalid_request", f"Cannot reschedule a session while student '{student['student_id']}' is {student['status']}.")

    if session["status"] == "cancelled":
        raise ToolError("invalid_request", f"Session '{session_id}' is cancelled and cannot be rescheduled.")

    old_dt = parse_iso_datetime(session["start"])
    if session["status"] == "completed" or old_dt < store.now:
        raise ToolError("invalid_request", f"Session '{session_id}' has already occurred and cannot be rescheduled.")

    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", new_dt_raw):
        raise ToolError(
            "needs_clarification",
            "Please provide both a date and a specific time with timezone (e.g. 2026-12-28T17:30:00+05:30).",
        )

    try:
        new_dt = parse_iso_datetime(new_dt_raw)
    except ValueError as exc:
        raise ToolError("invalid_request", f"Invalid 'new_datetime': {exc}") from exc

    if new_dt <= store.now:
        raise ToolError("invalid_request", "New session time must be in the future.")

    min_notice = timedelta(hours=12)
    if (old_dt - store.now) < min_notice:
        raise ToolError("invalid_request", "Rescheduling requires at least 12 hours' notice before the current session.")
    if (new_dt - store.now) < min_notice:
        raise ToolError("invalid_request", "New session time must be at least 12 hours from now.")

    if _is_winter_break(new_dt):
        raise ToolError("invalid_request", "No sessions can be scheduled during the winter break (30 December to 3 January).")

    month_key = (student["student_id"], store.now.year, store.now.month)
    if store.reschedule_counts.get(month_key, 0) >= 3:
        raise ToolError("invalid_request", f"Student '{student['student_id']}' has reached the monthly limit of 3 reschedules.")

    duration = session["duration_min"]
    for other in store.sessions.values():
        if other["session_id"] == session_id or other["status"] == "cancelled":
            continue
        other_start = parse_iso_datetime(other["start"])
        if other["student_id"] == session["student_id"] and _overlaps(new_dt, duration, other_start, other["duration_min"]):
            raise ToolError("invalid_request", f"Student '{session['student_id']}' already has another session at that time.")
        if other.get("mentor_id") and other["mentor_id"] == session.get("mentor_id") and _overlaps(new_dt, duration, other_start, other["duration_min"]):
            raise ToolError("invalid_request", f"Mentor '{session['mentor_name']}' is not available at that time.")

    old_start_iso = old_dt.isoformat()
    new_start_iso = new_dt.isoformat()
    session["start"] = new_start_iso
    store.reschedule_counts[month_key] = store.reschedule_counts.get(month_key, 0) + 1

    store.append_action_log(
        {
            "action": "reschedule_session",
            "caller_id": caller_id,
            "role": role,
            "timestamp": store.now.isoformat(),
            "session_id": session_id,
            "student_id": session["student_id"],
            "old_start": old_start_iso,
            "new_start": new_start_iso,
        }
    )
    return {"session": _format_session(session)}


def escalate_to_coach(store: DataStore, caller_id: str, role: str, args: dict[str, Any]) -> dict[str, Any]:
    student_id = _require_non_empty_str(args, "student_id")
    reason = _require_non_empty_str(args, "reason")
    summary = _require_non_empty_str(args, "summary")

    student = authorize_student(store, caller_id, role, student_id)
    task_id = store.next_task_id()
    coach_id = student["coach_id"]

    store.append_action_log(
        {
            "action": "escalate_to_coach",
            "caller_id": caller_id,
            "role": role,
            "timestamp": store.now.isoformat(),
            "task_id": task_id,
            "student_id": student_id,
            "coach_id": coach_id,
            "reason": reason,
            "summary": summary,
        }
    )
    return {
        "task": {
            "task_id": task_id,
            "student_id": student_id,
            "coach_id": coach_id,
            "reason": reason,
        }
    }


def log_feedback(store: DataStore, caller_id: str, role: str, args: dict[str, Any]) -> dict[str, Any]:
    student_id = _require_non_empty_str(args, "student_id")
    text = _require_non_empty_str(args, "text")

    authorize_student(store, caller_id, role, student_id)
    feedback_id = store.next_feedback_id()

    store.append_action_log(
        {
            "action": "log_feedback",
            "caller_id": caller_id,
            "role": role,
            "timestamp": store.now.isoformat(),
            "feedback_id": feedback_id,
            "student_id": student_id,
            "text": text,
        }
    )
    return {
        "feedback": {
            "feedback_id": feedback_id,
            "student_id": student_id,
        }
    }


TOOL_HANDLERS: dict[str, Callable[[DataStore, str, str, dict[str, Any]], dict[str, Any]]] = {
    "list_students": list_students,
    "get_roadmap": get_roadmap,
    "list_sessions": list_sessions,
    "get_progress": get_progress,
    "search_faqs": search_faqs,
    "reschedule_session": reschedule_session,
    "escalate_to_coach": escalate_to_coach,
    "log_feedback": log_feedback,
}

TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "list_students",
        "description": (
            "List the students that the authenticated caller is authorized to view or act for, "
            "optionally filtered by a case-insensitive substring of the student's name. "
            "Call this first when you need a student_id (for example when a parent has multiple children "
            "or a coach asks about a student by name). Returns empty list if no students match."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "name": {
                    "type": "string",
                    "description": "Optional partial or full student name to filter by (case-insensitive).",
                }
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "get_roadmap",
        "description": (
            "Retrieve a student's personal roadmap of goals and milestones (with status and due dates). "
            "Use for questions like 'what is left on my roadmap?' or 'when is my next milestone due?'. "
            "Returns 'not_found' if the student does not have a roadmap yet, or 'forbidden' if unauthorized."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "student_id": {
                    "type": "string",
                    "description": "The student's unique ID (e.g. 'ST001').",
                }
            },
            "required": ["student_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "list_sessions",
        "description": (
            "List mentor sessions for a student, sorted earliest first. "
            "Pass status='upcoming' for future non-cancelled sessions, status='past' for past non-cancelled sessions, "
            "or omit status to see all sessions (including cancelled ones). "
            "Returns 'forbidden' if the caller cannot access this student."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "student_id": {
                    "type": "string",
                    "description": "The student's unique ID (e.g. 'ST001').",
                },
                "status": {
                    "type": "string",
                    "enum": ["upcoming", "past"],
                    "description": "Optional filter: 'upcoming', 'past', or omit to return all sessions.",
                },
            },
            "required": ["student_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_progress",
        "description": (
            "Retrieve dated progress log entries for a student, sorted earliest first. "
            "Optionally filter with inclusive 'from' and 'to' dates (YYYY-MM-DD). "
            "Returns an empty list if no entries exist in the range, or 'forbidden' if unauthorized."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "student_id": {
                    "type": "string",
                    "description": "The student's unique ID (e.g. 'ST012').",
                },
                "from": {
                    "type": "string",
                    "description": "Optional inclusive start date in YYYY-MM-DD format.",
                },
                "to": {
                    "type": "string",
                    "description": "Optional inclusive end date in YYYY-MM-DD format.",
                },
            },
            "required": ["student_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "search_faqs",
        "description": (
            "Search Alcovia program FAQs and policies (e.g. rescheduling rules, winter break, refunds, "
            "workshops, payments). Automatically returns the most up-to-date policy and filters out "
            "internal-only entries for teens and parents."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Natural-language question or keywords to search FAQs for.",
                }
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "reschedule_session",
        "description": (
            "Move an upcoming, non-cancelled session to a new date and time. "
            "Enforces program rules: at least 12 hours' notice, max 3 reschedules per student per month, "
            "no sessions during winter break (30 Dec to 3 Jan), active student status, and no student or mentor conflicts. "
            "Returns 'needs_clarification' if only a date without a time is supplied, 'invalid_request' if a rule is violated, "
            "or 'forbidden' if unauthorized."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "session_id": {
                    "type": "string",
                    "description": "The session's unique ID (e.g. 'S005').",
                },
                "new_datetime": {
                    "type": "string",
                    "description": "New start date and time in ISO-8601 format with timezone (e.g. '2026-12-28T17:30:00+05:30').",
                },
            },
            "required": ["session_id", "new_datetime"],
            "additionalProperties": False,
        },
    },
    {
        "name": "escalate_to_coach",
        "description": (
            "Create a follow-up task for the student's assigned guidance coach when a request cannot be "
            "handled directly (e.g. mentor change, programme pause, billing/refund request, or sensitive concern). "
            "Logs the escalation and returns the created task ID."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "student_id": {
                    "type": "string",
                    "description": "The student's unique ID (e.g. 'ST009').",
                },
                "reason": {
                    "type": "string",
                    "description": "Short category or reason code (e.g. 'mentor_change', 'program_pause', 'support').",
                },
                "summary": {
                    "type": "string",
                    "description": "Clear, concise summary of what the caller asked for and relevant context.",
                },
            },
            "required": ["student_id", "reason", "summary"],
            "additionalProperties": False,
        },
    },
    {
        "name": "log_feedback",
        "description": (
            "Record feedback, praise, or a complaint about a session, workshop, or the programme for a student. "
            "Logs the entry and returns a feedback_id."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "student_id": {
                    "type": "string",
                    "description": "The student's unique ID (e.g. 'ST010').",
                },
                "text": {
                    "type": "string",
                    "description": "The feedback or complaint text to record.",
                },
            },
            "required": ["student_id", "text"],
            "additionalProperties": False,
        },
    },
]
