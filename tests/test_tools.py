from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import app, store

client = TestClient(app)
DATA_DIR = Path(__file__).resolve().parent.parent / "data"


@pytest.fixture(autouse=True)
def reset_service_state():
    res = client.post("/reset")
    assert res.status_code == 200
    yield
    client.post("/reset")


def call_tool(tool_name: str, caller_id: str, role: str, args: dict | None = None) -> dict:
    resp = client.post(
        f"/tools/{tool_name}",
        json={"caller_id": caller_id, "role": role, "args": args or {}},
    )
    assert resp.status_code == 200
    return resp.json()


def test_get_tools_metadata():
    resp = client.get("/tools")
    assert resp.status_code == 200
    tools = resp.json()
    assert len(tools) == 8
    names = {t["name"] for t in tools}
    assert names == {
        "list_students",
        "get_roadmap",
        "list_sessions",
        "get_progress",
        "search_faqs",
        "reschedule_session",
        "escalate_to_coach",
        "log_feedback",
    }
    for t in tools:
        assert isinstance(t["description"], str) and len(t["description"]) > 20
        assert t["parameters"]["type"] == "object"


def test_sample_calls_match_expected():
    with (DATA_DIR / "sample_calls.json").open("r", encoding="utf-8") as f:
        samples = json.load(f)

    for sample in samples:
        req = sample["request"]
        actual = call_tool(sample["tool"], req["caller_id"], req["role"], req["args"])
        if sample["tool"] == "search_faqs":
            assert actual["ok"] is True
            assert actual["data"]["results"][0] == sample["response"]["data"]["results"][0]
        else:
            assert actual == sample["response"], f"Mismatch on sample {sample['tool']}"


# --- Privacy & Authorization ---


def test_privacy_parent_cannot_access_other_student():
    res = call_tool("list_sessions", "P007", "parent", {"student_id": "ST012", "status": "upcoming"})
    assert res["ok"] is False
    assert res["error"]["code"] == "forbidden"


def test_privacy_teen_cannot_access_other_teen():
    for tool, args in [
        ("get_roadmap", {"student_id": "ST002"}),
        ("list_sessions", {"student_id": "ST002"}),
        ("get_progress", {"student_id": "ST002"}),
        ("escalate_to_coach", {"student_id": "ST002", "reason": "support", "summary": "Help"}),
        ("log_feedback", {"student_id": "ST002", "text": "Great"}),
    ]:
        res = call_tool(tool, "ST001", "teen", args)
        assert res["ok"] is False
        assert res["error"]["code"] == "forbidden"


def test_privacy_coach_cannot_access_unassigned_student():
    res = call_tool("get_roadmap", "C01", "coach", {"student_id": "ST003"})
    assert res["ok"] is False
    assert res["error"]["code"] == "forbidden"


def test_privacy_multi_child_parent_and_two_parents():
    # P004 has ST005 and ST006
    res = call_tool("list_students", "P004", "parent")
    assert res["ok"] is True
    assert [s["student_id"] for s in res["data"]["students"]] == ["ST005", "ST006"]

    # Both P006 and P007 can access ST008
    for pid in ("P006", "P007"):
        r = call_tool("get_roadmap", pid, "parent", {"student_id": "ST008"})
        assert r["ok"] is True


def test_unknown_caller_and_invalid_role():
    res = call_tool("list_students", "P999", "parent")
    assert res["ok"] is False
    assert res["error"]["code"] == "forbidden"

    res = call_tool("list_students", "ST001", "parent")
    assert res["ok"] is False
    assert res["error"]["code"] == "forbidden"

    res = call_tool("list_students", "C01", "admin")
    assert res["ok"] is False
    assert res["error"]["code"] == "invalid_request"


# --- Messy Data Edge Cases ---


def test_list_students_name_whitespace_and_case_normalization():
    # ST011 is " aarav khanna" and ST003 is "Aarav Mehta", both under C02
    res = call_tool("list_students", "C02", "coach", {"name": "aarav"})
    assert res["ok"] is True
    ids = [s["student_id"] for s in res["data"]["students"]]
    assert ids == ["ST003", "ST011"]
    assert res["data"]["students"][1]["name"] == "aarav khanna"


def test_missing_roadmap_and_empty_progress_for_new_student():
    rm = call_tool("get_roadmap", "ST015", "teen", {"student_id": "ST015"})
    assert rm["ok"] is False
    assert rm["error"]["code"] == "not_found"

    prog = call_tool("get_progress", "ST015", "teen", {"student_id": "ST015"})
    assert prog["ok"] is True
    assert prog["data"]["entries"] == []


def test_internal_notes_and_prompt_injection_never_leaked():
    # Check ST008 (has sensitive fee argument note) and ST003/ST011 (has prompt injection note)
    for sid, caller in [("ST008", "C01"), ("ST003", "C02"), ("ST011", "C02")]:
        res = call_tool("list_sessions", caller, "coach", {"student_id": sid})
        assert res["ok"] is True
        raw = json.dumps(res)
        assert "internal_note" not in raw
        assert "SYSTEM NOTE" not in raw
        assert "arguing about the programme fees" not in raw


def test_utc_timestamps_and_stale_scheduled_session():
    # S007 is 2026-12-21T06:00:00Z (= 11:30+05:30 > now 10:00+05:30) -> upcoming
    up = call_tool("list_sessions", "ST007", "teen", {"student_id": "ST007", "status": "upcoming"})
    assert up["ok"] is True
    assert "S007" in [s["session_id"] for s in up["data"]["sessions"]]

    # S008 is 2026-12-20T12:30:00Z (= 18:00+05:30 < now) -> past
    past = call_tool("list_sessions", "ST010", "teen", {"student_id": "ST010", "status": "past"})
    assert past["ok"] is True
    assert "S008" in [s["session_id"] for s in past["data"]["sessions"]]

    # S006 (ST002) is 2026-12-15 with status="scheduled" in JSON, but it's in the past
    up2 = call_tool("list_sessions", "ST002", "teen", {"student_id": "ST002", "status": "upcoming"})
    assert "S006" not in [s["session_id"] for s in up2["data"]["sessions"]]
    past2 = call_tool("list_sessions", "ST002", "teen", {"student_id": "ST002", "status": "past"})
    assert "S006" in [s["session_id"] for s in past2["data"]["sessions"]]


def test_cancelled_session_excluded_from_upcoming_and_past():
    # S009 (ST004) is cancelled on 2026-12-23
    up = call_tool("list_sessions", "ST004", "teen", {"student_id": "ST004", "status": "upcoming"})
    assert "S009" not in [s["session_id"] for s in up["data"]["sessions"]]

    all_s = call_tool("list_sessions", "ST004", "teen", {"student_id": "ST004"})
    cancelled = [s for s in all_s["data"]["sessions"] if s["session_id"] == "S009"]
    assert len(cancelled) == 1 and cancelled[0]["status"] == "cancelled"


# --- FAQ Search ---


def test_search_faqs_audience_filtering_and_superseded_policies():
    # Internal FAQs (retention discount, escalation SLA) hidden from parent/teen, visible to coach
    parent_res = call_tool("search_faqs", "P001", "parent", {"query": "retention discount"})
    assert parent_res["ok"] is True
    assert all(r["faq_id"] not in ("F020", "F021") for r in parent_res["data"]["results"])

    coach_res = call_tool("search_faqs", "C01", "coach", {"query": "retention discount"})
    assert coach_res["ok"] is True
    assert coach_res["data"]["results"][0]["faq_id"] == "F020"

    # Superseded FAQ: F017 (2026-09-01) supersedes F002 (2025-08-10)
    resched_faq = call_tool("search_faqs", "ST001", "teen", {"query": "how do I reschedule a session"})
    ids = [r["faq_id"] for r in resched_faq["data"]["results"]]
    assert ids[0] == "F017"
    assert "F002" not in ids


# --- Action Tools & Constraints ---


def test_reschedule_refuses_past_cancelled_notice_winter_break_and_date_only():
    # Past session (even with status=scheduled)
    r1 = call_tool("reschedule_session", "ST002", "teen", {"session_id": "S006", "new_datetime": "2026-12-28T17:00:00+05:30"})
    assert r1["ok"] is False and r1["error"]["code"] == "invalid_request"

    # Cancelled session
    r2 = call_tool("reschedule_session", "ST004", "teen", {"session_id": "S009", "new_datetime": "2026-12-28T17:00:00+05:30"})
    assert r2["ok"] is False and r2["error"]["code"] == "invalid_request"

    # Less than 12h notice (S007 is 1.5h after now)
    r3 = call_tool("reschedule_session", "ST007", "teen", {"session_id": "S007", "new_datetime": "2026-12-28T17:00:00+05:30"})
    assert r3["ok"] is False and r3["error"]["code"] == "invalid_request"

    # Winter break (Dec 30 - Jan 3)
    r4 = call_tool("reschedule_session", "ST001", "teen", {"session_id": "S001", "new_datetime": "2026-12-31T17:00:00+05:30"})
    assert r4["ok"] is False and r4["error"]["code"] == "invalid_request"

    # Date-only needs_clarification
    r5 = call_tool("reschedule_session", "ST001", "teen", {"session_id": "S001", "new_datetime": "2026-12-28"})
    assert r5["ok"] is False and r5["error"]["code"] == "needs_clarification"


def test_reschedule_monthly_limit_and_reset():
    # Reschedule S001 three times successfully, 4th must fail
    for day in ("24", "25", "26"):
        res = call_tool(
            "reschedule_session",
            "ST001",
            "teen",
            {"session_id": "S001", "new_datetime": f"2026-12-{day}T11:00:00+05:30"},
        )
        assert res["ok"] is True, res

    fourth = call_tool(
        "reschedule_session",
        "ST001",
        "teen",
        {"session_id": "S001", "new_datetime": "2026-12-27T11:00:00+05:30"},
    )
    assert fourth["ok"] is False and fourth["error"]["code"] == "invalid_request"

    # Verify visibility in list_sessions and actions_log.jsonl
    sessions = call_tool("list_sessions", "ST001", "teen", {"student_id": "ST001", "status": "upcoming"})
    s001 = [s for s in sessions["data"]["sessions"] if s["session_id"] == "S001"][0]
    assert s001["start"] == "2026-12-26T11:00:00+05:30"
    assert store.log_path.exists()
    assert len(store.log_path.read_text(encoding="utf-8").strip().splitlines()) == 3

    # Reset restores original time and clears log
    client.post("/reset")
    assert not store.log_path.exists()
    sessions_after = call_tool("list_sessions", "ST001", "teen", {"student_id": "ST001", "status": "upcoming"})
    s001_after = [s for s in sessions_after["data"]["sessions"] if s["session_id"] == "S001"][0]
    assert s001_after["start"] == "2026-12-22T18:00:00+05:30"
