"""Attach the gates to Claude Code without touching any tracked file or `.claude/`.

`es setup claude` writes `.es/adapters/claude/settings.json` and `.es/adapters/instructions.md`.
`es cc` starts `claude --settings <that file> --append-system-prompt-file <instructions>`.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import sys
from pathlib import Path

MATCHER = "Edit|Write|MultiEdit|NotebookEdit"

INSTRUCTIONS = """\
# EsWorkflow brain: standing instructions

This repository has an EsWorkflow brain (a code graph, flags and hard rules).

- Flags (red, orange, watch) and hard rules are set by the developer only. Do not try to change,
  remove or work around them.
- Do not edit files under `.es/`. The brain folder is managed by the `es` tool.
- When a hook adds a node card or a note about flagged code to your context, read it before you
  edit, and check the listed callers and tests after the edit.
- A red flag stops the edit and asks the developer. Explain why the change is needed and wait.
"""


class SetupError(RuntimeError):
    pass


def adapter_dir(ctx) -> Path:
    return ctx.brain / "adapters"


def settings_path(ctx) -> Path:
    return adapter_dir(ctx) / "claude" / "settings.json"


def instructions_path(ctx) -> Path:
    return adapter_dir(ctx) / "instructions.md"


def mcp_config_path(ctx) -> Path:
    return adapter_dir(ctx) / "claude" / "mcp.json"


def executable(name: str) -> Path:
    found = shutil.which(name)
    if found:
        return Path(found).resolve()
    candidate = Path(sys.executable).parent / name
    if candidate.exists():
        return candidate
    raise SetupError(f"cannot find the {name} script: install EsWorkflow (uv tool install .)")


def hook_executable() -> Path:
    return executable("es-hook")


def mcp_config(mcp_executable: Path) -> dict:
    return {
        "mcpServers": {
            "brain": {
                "type": "stdio",
                "command": str(mcp_executable),
                "args": [],
                "env": {"ES_PROVIDER": "claude"},
            }
        }
    }


def hook_command(executable: Path, event: str) -> str:
    path = str(executable)
    quoted = shlex.quote(path) if any(c.isspace() for c in path) else path
    return f"{quoted} claude {event}"


SESSION_EVENTS = (
    ("SessionStart", "session-start", 10),
    ("Stop", "stop", 10),
    ("SessionEnd", "session-end", 5),
    ("PreCompact", "pre-compact", 10),
)


def settings(executable: Path) -> dict:
    def entry(event: str, timeout: int, matcher: str | None = None) -> dict:
        item: dict = {
            "hooks": [
                {"type": "command", "command": hook_command(executable, event), "timeout": timeout}
            ]
        }
        if matcher:
            item = {"matcher": matcher, **item}
        return item

    hooks = {
        "PreToolUse": [entry("pre-edit", 10, MATCHER)],
        "PostToolUse": [entry("post-edit", 20, MATCHER)],
    }
    for name, event, timeout in SESSION_EVENTS:
        hooks[name] = [entry(event, timeout)]
    return {"hooks": hooks}


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def setup_claude(ctx, hook_exe: Path | None = None, mcp_exe: Path | None = None) -> list[Path]:
    hook_exe = hook_exe or hook_executable()
    mcp_exe = mcp_exe or executable("es-mcp")
    _write(settings_path(ctx), json.dumps(settings(hook_exe), indent=2) + "\n")
    _write(mcp_config_path(ctx), json.dumps(mcp_config(mcp_exe), indent=2) + "\n")
    _write(instructions_path(ctx), INSTRUCTIONS)
    return [settings_path(ctx), mcp_config_path(ctx), instructions_path(ctx)]


def is_set_up(ctx) -> bool:
    return all(
        p.is_file() for p in (settings_path(ctx), mcp_config_path(ctx), instructions_path(ctx))
    )


def cc_argv(ctx, args: list[str]) -> list[str]:
    return [
        "claude",
        "--settings",
        str(settings_path(ctx)),
        "--mcp-config",
        str(mcp_config_path(ctx)),
        "--append-system-prompt-file",
        str(instructions_path(ctx)),
        *args,
    ]
