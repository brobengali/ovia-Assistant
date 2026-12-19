from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.store import DataStore, ToolError
from app.tools import TOOL_DEFINITIONS, TOOL_HANDLERS

app = FastAPI(title="Alcovia Assistant Tool Layer")
store = DataStore()


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(_: Request, exc: RequestValidationError) -> JSONResponse:
    return JSONResponse(
        status_code=200,
        content={"ok": False, "error": {"code": "invalid_request", "message": str(exc)}},
    )


@app.get("/tools")
def get_tools() -> list[dict[str, Any]]:
    return TOOL_DEFINITIONS


@app.post("/reset")
def reset_state() -> dict[str, Any]:
    store.reset()
    return {"ok": True, "data": {"reset": True}}


@app.post("/tools/{tool_name}")
async def call_tool(tool_name: str, request: Request) -> JSONResponse:
    handler = TOOL_HANDLERS.get(tool_name)
    if handler is None:
        return JSONResponse(
            status_code=404,
            content={"ok": False, "error": {"code": "not_found", "message": f"Unknown tool '{tool_name}'."}},
        )

    try:
        body = await request.json()
    except Exception:
        return JSONResponse(
            status_code=200,
            content={"ok": False, "error": {"code": "invalid_request", "message": "Request body must be valid JSON."}},
        )

    if not isinstance(body, dict):
        return JSONResponse(
            status_code=200,
            content={"ok": False, "error": {"code": "invalid_request", "message": "Request body must be a JSON object."}},
        )

    caller_id = body.get("caller_id")
    role = body.get("role")
    args = body.get("args")
    if args is None:
        args = {}
    if not isinstance(args, dict):
        return JSONResponse(
            status_code=200,
            content={"ok": False, "error": {"code": "invalid_request", "message": "'args' must be a JSON object."}},
        )

    try:
        data = handler(store, caller_id, role, args)
        return JSONResponse(status_code=200, content={"ok": True, "data": data})
    except ToolError as err:
        return JSONResponse(
            status_code=200,
            content={"ok": False, "error": {"code": err.code, "message": err.message}},
        )
