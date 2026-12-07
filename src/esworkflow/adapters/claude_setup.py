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


def hook_executable() -> Path:
    found = shutil.which("es-hook")
    if found:
        return Path(found).resolve()
    candidate = Path(sys.executable).parent / "es-hook"
    if candidate.exists():
        return candidate
    raise SetupError("cannot find the es-hook script: install EsWorkflow (uv tool install .)")


def hook_command(executable: Path, event: str) -> str:
    path = str(executable)
    quoted = shlex.quote(path) if any(c.isspace() for c in path) else path
    return f"{quoted} claude {event}"


def settings(executable: Path) -> dict:
    return {
        "hooks": {
            "PreToolUse": [
                {
                    "matcher": MATCHER,
                    "hooks": [
                        {
                            "type": "command",
                            "command": hook_command(executable, "pre-edit"),
                            "timeout": 10,
                        }
                    ],
                }
            ],
            "PostToolUse": [
                {
                    "matcher": MATCHER,
                    "hooks": [
                        {
                            "type": "command",
                            "command": hook_command(executable, "post-edit"),
                            "timeout": 20,
                        }
                    ],
                }
            ],
        }
    }


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def setup_claude(ctx, executable: Path | None = None) -> tuple[Path, Path]:
    executable = executable or hook_executable()
    _write(settings_path(ctx), json.dumps(settings(executable), indent=2) + "\n")
    _write(instructions_path(ctx), INSTRUCTIONS)
    return settings_path(ctx), instructions_path(ctx)


def is_set_up(ctx) -> bool:
    return settings_path(ctx).is_file() and instructions_path(ctx).is_file()


def cc_argv(ctx, args: list[str]) -> list[str]:
    return [
        "claude",
        "--settings",
        str(settings_path(ctx)),
        "--append-system-prompt-file",
        str(instructions_path(ctx)),
        *args,
    ]
