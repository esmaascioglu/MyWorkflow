"""Hook entry point: `es-hook <provider> <event>`, one JSON object on stdin.

Fails open: on any unexpected error it logs and exits 0 with no output. A repository without a
brain is left alone before anything else is imported.
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

from esworkflow.paths import find_brain

EVENTS = ("pre-edit", "post-edit", "session-start", "stop", "session-end", "pre-compact")
PROVIDERS = ("claude",)


def _log_error(brain: Path, provider: str, event: str, payload: dict, started: float) -> None:
    import traceback

    try:
        logs = brain / "logs"
        logs.mkdir(mode=0o700, exist_ok=True)
        with open(logs / "hook-errors.log", "a", encoding="utf-8") as fh:
            from esworkflow.timeutil import utc_now

            fh.write(f"--- {utc_now()} {provider} {event}\n{traceback.format_exc()}\n")
    except Exception:
        pass
    try:
        from esworkflow import db
        from esworkflow.timeutil import utc_now

        conn = db.connect(brain / db.DB_NAME)
        try:
            exc = sys.exc_info()[1]
            conn.execute(
                "INSERT INTO hook_log(session_id, provider, event, ms, error, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    str(payload.get("session_id") or ""),
                    provider,
                    event,
                    (time.perf_counter() - started) * 1000,
                    f"{type(exc).__name__}: {exc}"[:500],
                    utc_now(),
                ),
            )
        finally:
            conn.close()
    except Exception:
        pass


def _debug_payload(brain: Path, event: str, raw: str) -> None:
    from esworkflow.timeutil import utc_now

    folder = brain / "logs" / "payloads"
    folder.mkdir(parents=True, exist_ok=True)
    stamp = utc_now().replace(":", "")
    (folder / f"{event}-{stamp}-{os.getpid()}.json").write_text(raw, encoding="utf-8")


def _adapter(provider: str):
    from esworkflow.hooks import claude

    return claude


def _edit_event(adapter, event: str, payload: dict, open_ctx) -> str | None:
    from esworkflow.guard import gates

    req = adapter.edit_request(payload)
    if req is None:
        return None
    ctx = open_ctx(req.cwd, fast=True)
    try:
        gate = gates.pre_edit if event == "pre-edit" else gates.post_edit
        decision = gate(ctx, req)
    finally:
        ctx.close()
    out = adapter.render(event, decision)
    return json.dumps(out) if out else None


def _session_event(adapter, event, payload, ctx, session_id, cwd) -> str | None:
    from esworkflow.guard import gates

    provider = adapter.PROVIDER
    if event == "session-start":
        context = gates.session_start(ctx, session_id, provider, cwd, payload.get("source"))
        out = adapter.render_session_start(context)
    elif event == "stop":
        decision = gates.stop(
            ctx,
            session_id,
            provider,
            cwd,
            bool(payload.get("stop_hook_active")),
            payload.get("last_assistant_message"),
        )
        out = adapter.render_stop(decision)
    elif event == "session-end":
        gates.session_end(ctx, session_id, provider, cwd)
        out = None
    else:  # pre-compact
        gates.pre_compact(ctx, session_id, provider, cwd)
        out = None
    return json.dumps(out) if out else None


def run(argv: list[str], stdin: str) -> str | None:
    """Returns the text to print, or None. Never raises."""
    if len(argv) != 2 or argv[0] not in PROVIDERS or argv[1] not in EVENTS:
        return None
    provider, event = argv
    try:
        payload = json.loads(stdin) if stdin.strip() else {}
    except ValueError:
        return None
    if not isinstance(payload, dict):
        return None
    brain = find_brain(Path(payload.get("cwd") or os.getcwd()))
    if brain is None:
        return None

    started = time.perf_counter()
    try:
        if os.environ.get("ES_HOOK_DEBUG") == "1":
            _debug_payload(brain, event, stdin)
        from esworkflow.brain import open_ctx

        adapter = _adapter(provider)
        if event in ("pre-edit", "post-edit"):
            return _edit_event(adapter, event, payload, open_ctx)
        session_id, cwd = adapter.session_fields(payload)
        ctx = open_ctx(cwd, fast=True)
        try:
            return _session_event(adapter, event, payload, ctx, session_id, cwd)
        finally:
            ctx.close()
    except Exception:
        _log_error(brain, provider, event, payload, started)
        return None


def main() -> None:
    try:
        stdin = sys.stdin.read()
    except Exception:
        stdin = ""
    out = run(sys.argv[1:], stdin)
    if out:
        sys.stdout.write(out + "\n")
        sys.stdout.flush()
    sys.exit(0)


if __name__ == "__main__":
    main()
