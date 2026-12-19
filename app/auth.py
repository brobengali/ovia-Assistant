from __future__ import annotations

from typing import Any

from app.store import DataStore, ToolError

VALID_ROLES = {"teen", "parent", "coach"}


def validate_caller(store: DataStore, caller_id: str, role: str) -> None:
    """Verify that role is valid and caller_id exists for that role."""
    if not isinstance(role, str) or role not in VALID_ROLES:
        raise ToolError("invalid_request", f"Invalid role '{role}'. Must be one of: teen, parent, coach.")
    if not isinstance(caller_id, str) or not caller_id.strip():
        raise ToolError("invalid_request", "caller_id must be a non-empty string.")

    if role == "teen" and caller_id not in store.students:
        raise ToolError("forbidden", f"Unknown teen caller '{caller_id}'.")
    if role == "parent" and caller_id not in store.parents:
        raise ToolError("forbidden", f"Unknown parent caller '{caller_id}'.")
    if role == "coach" and caller_id not in store.coaches:
        raise ToolError("forbidden", f"Unknown coach caller '{caller_id}'.")


def get_allowed_student_ids(store: DataStore, caller_id: str, role: str) -> list[str]:
    """Return the list of student_ids the authenticated caller is permitted to access."""
    validate_caller(store, caller_id, role)
    if role == "teen":
        return [caller_id]
    if role == "parent":
        return list(store.parents[caller_id]["student_ids"])
    return list(store.coaches[caller_id]["student_ids"])


def authorize_student(store: DataStore, caller_id: str, role: str, student_id: str) -> dict[str, Any]:
    """Ensure the student exists and the caller is authorized to access or act on them."""
    validate_caller(store, caller_id, role)
    if not isinstance(student_id, str) or not student_id.strip():
        raise ToolError("invalid_request", "student_id must be a non-empty string.")

    student = store.students.get(student_id)
    if student is None:
        raise ToolError("not_found", f"Student '{student_id}' was not found.")

    allowed = get_allowed_student_ids(store, caller_id, role)
    if student_id not in allowed:
        raise ToolError(
            "forbidden",
            f"Caller '{caller_id}' ({role}) is not authorized to access student '{student_id}'.",
        )
    return student
