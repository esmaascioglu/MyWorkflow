"""Attach the brain to Codex: `.codex/hooks.json` and `.codex/config.toml` in the repository root.

A file that git tracks is never changed (the snippet is printed instead). An untracked file is
merged: everything there is kept, only the brain entries are added or replaced, and the previous
file is copied to `.es/adapters/codex/backup/`. Both files are added to `.git/info/exclude`.
Codex runs project hooks only after the developer reviews and trusts them (`/hooks`); es never
tries to bypass that.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from esworkflow import paths
from esworkflow.adapters import skills
from esworkflow.adapters.claude_setup import SetupError, executable, hook_command
from esworkflow.timeutil import utc_now
from esworkflow.vault.files import write_atomic

MATCHER = "apply_patch|Edit|Write"
EVENTS = (
    ("PreToolUse", "pre-edit", 10, MATCHER),
    ("PostToolUse", "post-edit", 20, MATCHER),
    ("Stop", "stop", 10, None),
    ("SessionStart", "session-start", 10, None),
    ("SessionEnd", "session-end", 3, None),
    ("PreCompact", "pre-compact", 10, None),
)
HOOKS_REL = ".codex/hooks.json"
CONFIG_REL = ".codex/config.toml"
TRUST_NOTE = (
    "Next: start Codex in this repository (es cx), run /hooks, review the brain hooks and "
    "trust them. Codex runs project hooks only in a trusted project and only after they are "
    "trusted."
)


@dataclass
class CodexSetup:
    written: list[Path] = field(default_factory=list)
    skipped: list[tuple[Path, str]] = field(default_factory=list)  # (path, snippet to add)
    backups: list[Path] = field(default_factory=list)
    skills: skills.SkillReport | None = None


def is_tracked(root: Path, rel: str) -> bool:
    proc = subprocess.run(
        ["git", "ls-files", "--error-unmatch", rel], cwd=root, capture_output=True
    )
    return proc.returncode == 0


def _is_ours(entry: dict) -> bool:
    for hook in entry.get("hooks", []) or []:
        command = str(hook.get("command", ""))
        if "es-hook" in command and " codex " in f"{command} ":
            return True
    return False


def brain_hooks(hook_exe: Path) -> dict:
    hooks: dict[str, list] = {}
    for name, event, timeout, matcher in EVENTS:
        item: dict = {
            "hooks": [
                {
                    "type": "command",
                    "command": hook_command(hook_exe, event, "codex"),
                    "timeout": timeout,
                }
            ]
        }
        if matcher:
            item = {"matcher": matcher, **item}
        hooks[name] = [item]
    return {"hooks": hooks}


def merge_hooks(existing: dict, ours: dict) -> dict:
    merged = dict(existing)
    hooks = {k: list(v) for k, v in (existing.get("hooks") or {}).items()}
    for name, entries in ours["hooks"].items():
        kept = [e for e in hooks.get(name, []) if not _is_ours(e)]
        hooks[name] = kept + entries
    merged["hooks"] = hooks
    return merged


def brain_config_block(mcp_exe: Path) -> str:
    return (
        "[mcp_servers.brain]\n"
        f"command = {json.dumps(str(mcp_exe))}\n"
        "args = []\n"
        "startup_timeout_sec = 20\n"
        "\n"
        "[mcp_servers.brain.env]\n"
        'ES_PROVIDER = "codex"\n'
    )


def remove_brain_config(existing: str) -> str:
    """TOML text without the `[mcp_servers.brain]` tables (comments and every other table
    are kept)."""
    out: list[str] = []
    skipping = False
    for line in existing.splitlines():
        stripped = line.strip()
        if stripped.startswith("[") and not stripped.startswith("[["):
            header = stripped.strip("[]").strip().replace('"', "")
            skipping = header == "mcp_servers.brain" or header.startswith("mcp_servers.brain.")
        if not skipping:
            out.append(line)
    return "\n".join(out).rstrip()


def remove_brain_hooks(existing: dict) -> dict:
    """hooks.json content without the brain hooks; events left empty are dropped."""
    out = dict(existing)
    hooks = {}
    for name, entries in (existing.get("hooks") or {}).items():
        kept = [e for e in entries if not _is_ours(e)]
        if kept:
            hooks[name] = kept
    if hooks:
        out["hooks"] = hooks
    else:
        out.pop("hooks", None)
    return out


def merge_config(existing: str, block: str) -> str:
    """Remove the `[mcp_servers.brain]` tables from TOML text, then append the brain block."""
    text = remove_brain_config(existing)
    merged = (text + "\n\n" if text else "") + block
    tomllib.loads(merged)  # never write a file Codex cannot read
    return merged


def _backup(ctx, path: Path) -> Path:
    folder = ctx.brain / "adapters" / "codex" / "backup"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{path.name}.{utc_now().replace(':', '')}"
    shutil.copy2(path, target)
    return target


def _created(ctx, path: Path) -> bool:
    """True when es creates the file now, or created it in an earlier setup."""
    entry = skills.load_manifest(ctx).get("files", {}).get(str(path))
    if entry is not None and "created" in entry:
        return bool(entry["created"])
    return not path.exists()


def setup_codex(
    ctx, hook_exe: Path | None = None, mcp_exe: Path | None = None, home: Path | None = None
) -> CodexSetup:
    hook_exe = hook_exe or executable("es-hook")
    mcp_exe = mcp_exe or executable("es-mcp")
    result = CodexSetup()
    root = ctx.root

    hooks_path = root / HOOKS_REL
    ours = brain_hooks(hook_exe)
    if is_tracked(root, HOOKS_REL):
        result.skipped.append((hooks_path, json.dumps(ours, indent=2)))
    else:
        existing: dict = {}
        if hooks_path.exists():
            try:
                existing = json.loads(hooks_path.read_text(encoding="utf-8"))
            except json.JSONDecodeError as exc:
                raise SetupError(f"{hooks_path} is not valid JSON: {exc}") from exc
            result.backups.append(_backup(ctx, hooks_path))
        created = _created(ctx, hooks_path)
        text = json.dumps(merge_hooks(existing, ours), indent=2) + "\n"
        write_atomic(hooks_path, text)
        skills.record(ctx, hooks_path, "codex-hooks", "codex", text, created=created)
        result.written.append(hooks_path)

    config_path = root / CONFIG_REL
    block = brain_config_block(mcp_exe)
    if is_tracked(root, CONFIG_REL):
        result.skipped.append((config_path, block))
    else:
        existing_text = ""
        if config_path.exists():
            existing_text = config_path.read_text(encoding="utf-8")
            try:
                tomllib.loads(existing_text)
            except tomllib.TOMLDecodeError as exc:
                raise SetupError(f"{config_path} is not valid TOML: {exc}") from exc
            result.backups.append(_backup(ctx, config_path))
        created = _created(ctx, config_path)
        text = merge_config(existing_text, block)
        write_atomic(config_path, text)
        skills.record(ctx, config_path, "codex-config", "codex", text, created=created)
        result.written.append(config_path)

    for rel in (HOOKS_REL, CONFIG_REL):
        if paths.ensure_excluded(root, rel):
            skills.record_exclude(ctx.brain, rel)
    result.skills = skills.install_skills(ctx, "codex", home)
    return result


def has_codex_entry(ctx) -> bool:
    manifest = skills.load_manifest(ctx)
    return any(v.get("client") == "codex" for v in manifest.get("files", {}).values())


def cx_argv(args: list[str]) -> list[str]:
    return ["codex", *args]
