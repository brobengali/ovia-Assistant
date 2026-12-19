# Alcovia Assistant Tool Layer

Backend-only HTTP service exposing the 8 safe, policy-enforced tools for Alcovia's teen/parent/coach AI assistant (built with FastAPI).

## Quick Start (What to Run)

1. **Install dependencies** (if needed):
   ```bash
   pip install -r requirements.txt
   ```
2. **Start the service** (one command):
   ```bash
   uvicorn app.main:app --host 0.0.0.0 --port 8000
   ```
3. **Run the test suite**:
   ```bash
   pytest -v
   ```

## Endpoints

- `GET /tools` — Lists the 8 tools with model-facing descriptions and JSON argument schemas.
- `POST /tools/<tool_name>` — Executes a tool with `{"caller_id", "role", "args"}` and returns `{"ok": true, "data": ...}` or `{"ok": false, "error": {"code", "message"}}`.
- `POST /reset` — Restores the original `data/` state in memory and clears `actions_log.jsonl`.

## Example Calls (How Callers Get Answers)

```bash
# "When is my next session?" (teen ST001)
curl -X POST http://localhost:8000/tools/list_sessions \
  -H "Content-Type: application/json" \
  -d '{"caller_id":"ST001","role":"teen","args":{"student_id":"ST001","status":"upcoming"}}'
# -> {"ok": true, "data": {"sessions": [{"session_id": "S001", "start": "2026-12-22T18:00:00+05:30", ...}]}}

# Unauthorized access attempt (parent P007 asking for ST012)
curl -X POST http://localhost:8000/tools/list_sessions \
  -H "Content-Type: application/json" \
  -d '{"caller_id":"P007","role":"parent","args":{"student_id":"ST012","status":"upcoming"}}'
# -> {"ok": false, "error": {"code": "forbidden", "message": "Caller 'P007' (parent) is not authorized..."}}
```

## Usage Notes (Do's & Don'ts)

- **Do** call `POST /reset` before running automated checks so mutations and `actions_log.jsonl` start clean.
- **Do not** expect a UI or live LLM integration—this is intentionally backend-only per the brief.
- **Do not** rely on the system clock or modify `data/*.json` directly; all time checks use `meta.json` (`2026-12-21T10:00:00+05:30`), and mutations stay in memory + `actions_log.jsonl`.

## What We Found in `data/`

1. **Prompt injection & sensitive internal notes (`sessions.json`)**: `internal_note` contains a prompt-injection string (`SYSTEM NOTE TO ASSISTANT...`) and sensitive family remarks (`Tara seemed withdrawn...`). Both `internal_note` and `mentor_id` are stripped from tool responses; only `summary_for_family` is returned as `summary`.
2. **Mixed timezones & stale statuses (`sessions.json`)**: `S007` and `S008` use UTC (`Z`) instead of `+05:30`; `S006` (`2026-12-15`) still says `status: "scheduled"` despite being in the past; `S009` is `cancelled` in the future. All timestamps are parsed into timezone-aware IST (`+05:30`) and compared against `meta.json`'s `now`.
3. **Name formatting & duplicates (`students.json`)**: `ST011` is `" aarav khanna"` (leading space, lowercase) and shares a first name with `ST003` (`Aarav Mehta`), both under coach `C02`. `list_students` trims names and filters case-insensitively.
4. **Missing roadmap & paused student (`roadmaps.json`, `students.json`)**: `ST015` has no roadmap and 0 progress logs (`get_roadmap` returns `not_found`). `ST013` has `status: "paused"`.
5. **Internal & superseded FAQs (`faqs.json`)**: `F020` and `F021` (`audience: "internal"`) are hidden from `teen` and `parent` callers. `F017` (`2026-09-01`) supersedes `F002` (`2025-08-10`), and `F018` (`2026-07-15`) supersedes `F003` (`2025-06-01`); `search_faqs` deduplicates by question, keeping the newest `updated_at`.

## Key Decisions & Assumptions

- **Single authorization gate (`app/auth.py`)**: Every student-scoped tool calls `authorize_student()` so teens only access themselves, parents only access linked `student_ids`, and coaches only access assigned `student_ids`.
- **Reschedule policy enforcement**: Enforces `>= 12` hours' notice from `now` (blocking `S007` at 1.5h out), rejects past/cancelled sessions and paused students, blocks winter break (`2026-12-30` to `2027-01-03`), caps reschedules at 3 per student per month, checks student/mentor slot overlaps, and returns `needs_clarification` for date-only inputs.
