"""Claude Code payload adapter: hook stdin JSON -> EditRequest, GateDecision -> stdout JSON.

Checked against https://code.claude.com/docs/en/hooks on 2026-12-06. Standard library only.
"""

from __future__ import annotations

from pathlib import Path

from esworkflow.guard.gates import EditRequest, GateDecision

PROVIDER = "claude"
MAX_CONTEXT_CHARS = 9_500  # Claude Code caps additionalContext at 10,000 characters
EVENT_NAMES = {
    "pre-edit": "PreToolUse",
    "post-edit": "PostToolUse",
    "session-start": "SessionStart",
    "stop": "Stop",
    "session-end": "SessionEnd",
    "pre-compact": "PreCompact",
}


def edit_request(payload: dict) -> EditRequest | None:
    """None when the payload is not a file edit."""
    tool_input = payload.get("tool_input") or {}
    if not isinstance(tool_input, dict):
        return None
    file_path = tool_input.get("file_path") or tool_input.get("notebook_path")
    if not file_path or not isinstance(file_path, str):
        return None
    old_text = None
    if payload.get("tool_name") == "Edit" and not tool_input.get("replace_all"):
        value = tool_input.get("old_string")
        old_text = value if isinstance(value, str) and value else None
    # Write overwrites the whole file; MultiEdit and NotebookEdit are treated the same way
    # (all nodes of the file), which is the conservative choice.
    return EditRequest(
        session_id=str(payload.get("session_id") or "unknown"),
        provider=PROVIDER,
        cwd=Path(payload.get("cwd") or "."),
        file_path=file_path,
        old_text=old_text,
        can_ask=True,
    )


def _cap(text: str) -> str:
    if len(text) <= MAX_CONTEXT_CHARS:
        return text
    return text[: MAX_CONTEXT_CHARS - 1] + "…"


def render(event: str, decision: GateDecision | None) -> dict | None:
    """The JSON to print, or None to print nothing."""
    if decision is None:
        return None
    name = EVENT_NAMES[event]
    if event == "pre-edit" and decision.action in ("ask", "deny"):
        out = {
            "hookEventName": name,
            "permissionDecision": decision.action,
            "permissionDecisionReason": _cap(decision.reason or ""),
        }
        return {"hookSpecificOutput": out}
    # 'allow': never send permissionDecision, which would skip the client's own prompt.
    if decision.context:
        return {
            "hookSpecificOutput": {
                "hookEventName": name,
                "additionalContext": _cap(decision.context),
            }
        }
    return None


def session_fields(payload: dict) -> tuple[str, Path]:
    return str(payload.get("session_id") or "unknown"), Path(payload.get("cwd") or ".")


def render_session_start(context: str | None) -> dict | None:
    if not context:
        return None
    return {
        "hookSpecificOutput": {
            "hookEventName": "SessionStart",
            "additionalContext": _cap(context),
        }
    }


def render_stop(decision) -> dict | None:
    """Block: `{"decision": "block", "reason": ...}`. Allow: print nothing."""
    if decision is None or decision.action != "block":
        return None
    return {"decision": "block", "reason": decision.reason or ""}
