"""Install the four brain skills for Claude Code and Codex, at user level.

Each installed SKILL.md ends with a marker that carries the sha1 of the text above it. A file
whose marker is missing or does not match was written or edited by a person and is never
overwritten. Every written path is recorded in `.es/adapters/manifest.json`.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from esworkflow.timeutil import utc_now
from esworkflow.vault.files import write_atomic

TEMPLATES = Path(__file__).parent / "templates"
SKILL_NAMES = ("brain-edit", "brain-handoff", "brain-notes", "brain-review")
CLIENT_DIRS = {"claude": (".claude", "skills"), "codex": (".agents", "skills")}
_MARKER = re.compile(r"\n<!-- written by EsWorkflow \(es setup\); sha1=([0-9a-f]{40}) -->\n?$")


@dataclass
class SkillReport:
    written: list[Path] = field(default_factory=list)
    unchanged: list[Path] = field(default_factory=list)
    kept: list[Path] = field(default_factory=list)  # a person's file: not overwritten


def instructions_text() -> str:
    return (TEMPLATES / "instructions.md").read_text(encoding="utf-8")


def skills_dir(client: str, home: Path | None = None) -> Path:
    first, second = CLIENT_DIRS[client]
    return (home or Path.home()) / first / second


def _sha1(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


def render(name: str) -> str:
    body = (TEMPLATES / "skills" / name / "SKILL.md").read_text(encoding="utf-8")
    if not body.endswith("\n"):
        body += "\n"
    return f"{body}\n<!-- written by EsWorkflow (es setup); sha1={_sha1(body)} -->\n"


def written_by_es(text: str) -> bool:
    match = _MARKER.search(text)
    if not match:
        return False
    return _sha1(text[: match.start()]) == match.group(1)


def manifest_path(ctx) -> Path:
    return manifest_file(ctx.brain)


def manifest_file(brain: Path) -> Path:
    """`.es/adapters/manifest.json`: every file es wrote outside `.es/` and every line it
    added to the exclude file, so `es purge` removes exactly those."""
    return brain / "adapters" / "manifest.json"


def load_manifest(ctx) -> dict:
    return load_manifest_file(manifest_path(ctx))


def load_manifest_file(path: Path) -> dict:
    if path.is_file():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            pass
    return {"files": {}}


def record(ctx, path: Path, kind: str, client: str, text: str, **extra) -> None:
    manifest = load_manifest(ctx)
    manifest.setdefault("files", {})[str(path)] = {
        "kind": kind,
        "client": client,
        "sha1": _sha1(text),
        "written_at": utc_now(),
        **extra,
    }
    write_atomic(manifest_path(ctx), json.dumps(manifest, indent=2, sort_keys=True) + "\n")


def record_exclude(brain: Path, line: str) -> None:
    """Remember a line es added to `<git common dir>/info/exclude`."""
    path = manifest_file(brain)
    manifest = load_manifest_file(path)
    lines = manifest.setdefault("exclude", [])
    if line not in lines:
        lines.append(line)
    write_atomic(path, json.dumps(manifest, indent=2, sort_keys=True) + "\n")


def sha1_text(text: str) -> str:
    return _sha1(text)


def install_skills(ctx, client: str, home: Path | None = None) -> SkillReport:
    report = SkillReport()
    root = skills_dir(client, home)
    for name in SKILL_NAMES:
        target = root / name / "SKILL.md"
        text = render(name)
        if target.exists():
            current = target.read_text(encoding="utf-8", errors="replace")
            if current == text:
                report.unchanged.append(target)
                record(ctx, target, "skill", client, text)
                continue
            if not written_by_es(current):
                report.kept.append(target)
                continue
        write_atomic(target, text)
        record(ctx, target, "skill", client, text)
        report.written.append(target)
    return report
