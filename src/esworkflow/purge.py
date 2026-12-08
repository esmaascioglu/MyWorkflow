"""`es purge`: remove EsWorkflow from a repository, and only what es put there.

The plan is built first from `.es/adapters/manifest.json` (read before anything is deleted), then
carried out. A file the developer changed after es wrote it is kept or only cleaned of the brain
entries. Backups under `~/.es-backups/` are never touched.
"""

from __future__ import annotations

import json
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace

from esworkflow import gitutil, paths
from esworkflow.adapters import skills as skills_mod

LEGACY_EXCLUDE = (paths.EXCLUDE_LINE, ".codex/hooks.json", ".codex/config.toml")
_HOOK_LINE = re.compile(r"^\[ -x .+ \] && exec .+ check --staged \|\| exit 0$")


@dataclass
class Step:
    action: str  # stop | remove | clean | unexclude | keep
    path: str
    detail: str = ""

    def line(self) -> str:
        verb = {
            "stop": "stop",
            "remove": "remove",
            "clean": "remove the brain entries from",
            "keep": "keep",
            "unexclude": "remove from the exclude file:",
        }[self.action]
        return f"{verb} {self.path}" + (f" ({self.detail})" if self.detail else "")


@dataclass
class Plan:
    brain: Path
    root: Path
    exclude_file: Path
    hook_file: Path
    steps: list[Step] = field(default_factory=list)
    exclude_lines: list[str] = field(default_factory=list)
    worker_pid: int | None = None

    @property
    def removed(self) -> list[Step]:
        return [s for s in self.steps if s.action != "keep"]

    @property
    def kept(self) -> list[Step]:
        return [s for s in self.steps if s.action == "keep"]


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def is_es_hook(text: str, entry: dict | None) -> bool:
    """True when the pre-commit hook is exactly what es wrote."""
    if entry is not None:
        return skills_mod.sha1_text(text) == entry.get("sha1")
    from esworkflow.guard.check import HOOK_MARKER

    lines = text.split("\n")
    return (
        len(lines) == 4
        and lines[0] == "#!/bin/sh"
        and lines[1] == HOOK_MARKER
        and bool(_HOOK_LINE.match(lines[2]))
        and lines[3] == ""
    )


def _codex_created(brain: Path, path: Path, entry: dict) -> bool:
    if "created" in entry:
        return bool(entry["created"])
    backups = brain / "adapters" / "codex" / "backup"  # manifests from before sprint 4
    return not any(backups.glob(f"{path.name}.*")) if backups.is_dir() else True


def make_plan(cwd: Path, *, with_skills: bool = False) -> Plan:
    from esworkflow import jobs
    from esworkflow.adapters.codex_setup import is_tracked

    brain = paths.brain_dir(cwd)
    root = brain.parent
    common = gitutil.common_dir(cwd)
    plan = Plan(brain, root, common / "info" / "exclude", common / "hooks" / "pre-commit")
    manifest = skills_mod.load_manifest_file(skills_mod.manifest_file(brain))
    files: dict[str, dict] = manifest.get("files", {})

    plan.worker_pid = jobs.lock_holder(SimpleNamespace(brain=brain)) if brain.is_dir() else None
    if plan.worker_pid:
        plan.steps.append(Step("stop", f"background worker {plan.worker_pid}"))
    if brain.exists():
        plan.steps.append(Step("remove", str(brain), "the brain: database, notes, config"))

    recorded = manifest.get("exclude")
    if recorded is None:  # manifests from before sprint 4 did not record the lines
        codex_files = {Path(p).relative_to(root).as_posix() for p in files if _under(p, root)}
        recorded = [
            line for line in LEGACY_EXCLUDE if line == paths.EXCLUDE_LINE or line in codex_files
        ]
    present = [line.strip() for line in (_read(plan.exclude_file) or "").splitlines()]
    plan.exclude_lines = [line for line in recorded if line in present]
    for line in plan.exclude_lines:
        plan.steps.append(Step("unexclude", line))

    for raw, entry in sorted(files.items()):
        path = Path(raw)
        kind = entry.get("kind")
        if kind in ("codex-hooks", "codex-config"):
            plan.steps.append(_codex_step(brain, root, path, entry, is_tracked))
        elif kind == "skill":
            plan.steps.append(_skill_step(path, with_skills))

    if plan.hook_file.exists():
        hook_entry = files.get(str(plan.hook_file))
        text = _read(plan.hook_file)
        if text is not None and is_es_hook(text, hook_entry):
            plan.steps.append(Step("remove", str(plan.hook_file), "the pre-commit hook es wrote"))
        elif hook_entry is not None or (text and "EsWorkflow" in text):
            plan.steps.append(
                Step(
                    "keep", str(plan.hook_file), "the pre-commit hook was changed after es wrote it"
                )
            )
    return plan


def _under(raw: str, root: Path) -> bool:
    try:
        Path(raw).relative_to(root)
        return True
    except ValueError:
        return False


def _codex_step(brain: Path, root: Path, path: Path, entry: dict, is_tracked) -> Step:
    if not path.exists():
        return Step("keep", str(path), "already gone")
    if _under(str(path), root) and is_tracked(root, path.relative_to(root).as_posix()):
        return Step("keep", str(path), "tracked by git")
    text = _read(path)
    if text is None:
        return Step("keep", str(path), "cannot be read")
    if _codex_created(brain, path, entry) and skills_mod.sha1_text(text) == entry.get("sha1"):
        return Step("remove", str(path), "es created it")
    return Step("clean", str(path), "the rest of the file is yours")


def _skill_step(path: Path, with_skills: bool) -> Step:
    if not path.exists():
        return Step("keep", str(path), "already gone")
    if not with_skills:
        return Step("keep", str(path.parent), "user-level skill; --skills removes it")
    text = _read(path)
    if text is None or not skills_mod.written_by_es(text):
        return Step("keep", str(path.parent), "changed after es wrote it")
    return Step("remove", str(path.parent), "skill written by es")


def _clean_codex(path: Path) -> None:
    from esworkflow.adapters.codex_setup import remove_brain_config, remove_brain_hooks
    from esworkflow.vault.files import write_atomic

    text = path.read_text(encoding="utf-8")
    if path.suffix == ".json":
        data = remove_brain_hooks(json.loads(text))
        new = "" if not data else json.dumps(data, indent=2) + "\n"
    else:
        new = remove_brain_config(text)
        new = new + "\n" if new.strip() else ""
    if new:
        write_atomic(path, new)
    else:
        path.unlink()


def run_plan(plan: Plan) -> list[str]:
    """Carry out the plan. Returns problems (a step that could not be done)."""
    import os
    import signal
    import time

    problems: list[str] = []
    if plan.worker_pid:
        try:
            os.kill(plan.worker_pid, signal.SIGTERM)
            time.sleep(0.2)
        except OSError:
            pass
    for step in plan.steps:
        path = Path(step.path)
        try:
            if step.action == "remove" and path == plan.brain:
                shutil.rmtree(path)
            elif step.action == "remove" and path.is_dir():  # a skill folder
                _remove_skill(path)
            elif step.action == "remove":
                path.unlink(missing_ok=True)
            elif step.action == "clean":
                _clean_codex(path)
        except (OSError, ValueError) as exc:
            problems.append(f"{step.path}: {exc}")
    if plan.exclude_lines:
        _unexclude(plan.exclude_file, plan.exclude_lines)
    codex_dir = plan.root / ".codex"
    if codex_dir.is_dir() and not any(codex_dir.iterdir()):
        codex_dir.rmdir()
    return problems


def _remove_skill(folder: Path) -> None:
    (folder / "SKILL.md").unlink(missing_ok=True)
    if folder.is_dir() and not any(folder.iterdir()):
        folder.rmdir()


def _unexclude(exclude: Path, lines: list[str]) -> None:
    text = _read(exclude)
    if text is None:
        return
    wanted = list(lines)
    out = []
    for line in text.splitlines():
        if line.strip() in wanted:
            wanted.remove(line.strip())  # each recorded line once
            continue
        out.append(line)
    exclude.write_text("\n".join(out) + ("\n" if out else ""), encoding="utf-8")
