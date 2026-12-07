"""Codex payload adapter and `apply_patch` parser.

Codex sends file edits as `tool_name = "apply_patch"` with the patch text in
`tool_input.command`. Codex cannot show a permission prompt from a hook (`ask` is not
supported), so red flags are denied and the developer approves with `es approve`.
Standard library only.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from esworkflow.guard.gates import EditRequest, GateDecision
from esworkflow.hooks.claude import _cap, session_fields  # noqa: F401 - same payload fields

PROVIDER = "codex"
EVENT_NAMES = {
    "pre-edit": "PreToolUse",
    "post-edit": "PostToolUse",
    "session-start": "SessionStart",
    "stop": "Stop",
    "session-end": "SessionEnd",
    "pre-compact": "PreCompact",
}
_FILE_LINE = re.compile(r"^\*\*\* (?:Update|Add|Delete) File: (.+?)\s*$", re.M)


class PatchError(ValueError):
    pass


@dataclass
class Hunk:
    old_text: str  # context and removed lines, in order


@dataclass
class PatchFile:
    path: str
    action: str  # update | add | delete | move
    hunks: list[Hunk] = field(default_factory=list)
    move_to: str | None = None


def parse_patch(text: str) -> list[PatchFile]:
    lines = text.replace("\r\n", "\n").split("\n")
    start = next((i for i, line in enumerate(lines) if line.strip() == "*** Begin Patch"), None)
    if start is None:
        raise PatchError("no '*** Begin Patch' line")
    files: list[PatchFile] = []
    current: PatchFile | None = None
    hunk_lines: list[str] | None = None

    def close_hunk() -> None:
        nonlocal hunk_lines
        if current is not None and hunk_lines:
            current.hunks.append(Hunk("\n".join(hunk_lines)))
        hunk_lines = None

    for line in lines[start + 1 :]:
        if line.strip() == "*** End Patch":
            close_hunk()
            return files
        if line.startswith("*** Update File: "):
            close_hunk()
            current = PatchFile(line[len("*** Update File: ") :].strip(), "update")
            files.append(current)
        elif line.startswith("*** Add File: "):
            close_hunk()
            current = PatchFile(line[len("*** Add File: ") :].strip(), "add")
            files.append(current)
        elif line.startswith("*** Delete File: "):
            close_hunk()
            current = PatchFile(line[len("*** Delete File: ") :].strip(), "delete")
            files.append(current)
        elif line.startswith("*** Move to: "):
            if current is None:
                raise PatchError("'*** Move to' outside a file section")
            current.action = "move"
            current.move_to = line[len("*** Move to: ") :].strip()
        elif line.startswith("*** "):
            continue  # '*** End of File' and similar markers
        elif line.startswith("@@"):
            close_hunk()
            hunk_lines = []
        elif current is None:
            if line.strip():
                raise PatchError(f"text outside a file section: {line[:40]!r}")
        elif current.action == "add":
            continue
        elif line.startswith((" ", "-")):
            if hunk_lines is None:
                hunk_lines = []
            hunk_lines.append(line[1:])
        elif line.startswith("+"):
            if hunk_lines is None:
                hunk_lines = []
        elif line == "":
            if hunk_lines is not None:
                hunk_lines.append("")
        else:
            raise PatchError(f"unexpected patch line: {line[:40]!r}")
    raise PatchError("no '*** End Patch' line")


def patch_text(payload: dict) -> str | None:
    tool_input = payload.get("tool_input")
    if isinstance(tool_input, str):
        return tool_input if "*** Begin Patch" in tool_input else None
    if not isinstance(tool_input, dict):
        return None
    for key in ("command", "patch", "input"):
        value = tool_input.get(key)
        if isinstance(value, list):
            value = next((v for v in value if isinstance(v, str) and "*** Begin Patch" in v), None)
        if isinstance(value, str) and "*** Begin Patch" in value:
            return value
    return None


def _req(payload: dict, path: str, old_text: str | None) -> EditRequest:
    return EditRequest(
        session_id=str(payload.get("session_id") or "unknown"),
        provider=PROVIDER,
        cwd=Path(payload.get("cwd") or "."),
        file_path=path,
        old_text=old_text or None,
        can_ask=False,
    )


def edit_requests(payload: dict) -> tuple[list[EditRequest], list[str], bool]:
    """(requests for the pre-edit gate, every path the edit touches, parsed ok).

    One request per hunk of an updated file, one per added or deleted file, two for a move."""
    tool_input = payload.get("tool_input") or {}
    if isinstance(tool_input, dict) and isinstance(tool_input.get("file_path"), str):
        path = tool_input["file_path"]
        old = tool_input.get("old_string") if not tool_input.get("replace_all") else None
        return [_req(payload, path, old if isinstance(old, str) else None)], [path], True
    text = patch_text(payload)
    if text is None:
        return [], [], True
    try:
        files = parse_patch(text)
    except PatchError:
        paths = [m.strip() for m in _FILE_LINE.findall(text)]
        return [_req(payload, p, None) for p in paths], paths, False
    requests: list[EditRequest] = []
    paths: list[str] = []
    for f in files:
        paths.append(f.path)
        if f.action == "update" and f.hunks:
            requests += [_req(payload, f.path, h.old_text) for h in f.hunks]
        else:
            requests.append(_req(payload, f.path, None))
        if f.move_to:
            paths.append(f.move_to)
            requests.append(_req(payload, f.move_to, None))
    return requests, list(dict.fromkeys(paths)), True


def combine(decisions: list[GateDecision]) -> GateDecision:
    denies = [d for d in decisions if d.action in ("deny", "ask")]
    node_ids = list(dict.fromkeys(n for d in decisions for n in d.node_ids))
    if denies:
        reasons = list(dict.fromkeys(d.reason or "" for d in denies))
        return GateDecision("deny", " ".join(r for r in reasons if r), None, node_ids)
    contexts = list(dict.fromkeys(d.context for d in decisions if d.context))
    return GateDecision(
        "allow",
        None,
        "\n\n".join(contexts) or None,
        node_ids,
        cards=sum(d.cards for d in decisions),
        cache_hits=sum(d.cache_hits for d in decisions),
        cache_misses=sum(d.cache_misses for d in decisions),
    )


def render(event: str, decision: GateDecision | None) -> dict | None:
    if decision is None:
        return None
    name = EVENT_NAMES[event]
    if event == "pre-edit" and decision.action in ("deny", "ask"):  # Codex never gets 'ask'
        return {
            "hookSpecificOutput": {
                "hookEventName": name,
                "permissionDecision": "deny",
                "permissionDecisionReason": _cap(decision.reason or ""),
            }
        }
    if decision.context:
        return {
            "hookSpecificOutput": {
                "hookEventName": name,
                "additionalContext": _cap(decision.context),
            }
        }
    return None


def render_session_start(context: str | None) -> dict | None:
    """Codex gets the standing instructions through this hook (AGENTS.md is never touched)."""
    from esworkflow.adapters.skills import instructions_text

    text = instructions_text().strip()
    if context:
        text = f"{text}\n\n{context}"
    return {
        "hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": _cap(text)}
    }


def render_stop(decision) -> dict | None:
    if decision is None or decision.action != "block":
        return None
    return {"decision": "block", "reason": decision.reason or ""}
