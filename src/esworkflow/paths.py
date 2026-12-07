"""Where things live: repository root, main worktree, brain folder, exclude file.

Standard library only: the hook entry point imports this module.
"""

from __future__ import annotations

import os
from pathlib import Path

from esworkflow import gitutil

BRAIN_NAME = ".es"
EXCLUDE_LINE = ".es/"


class UnsupportedRepo(RuntimeError):
    """A bare repository, or another layout that EsWorkflow does not support."""


class OutsideRepo(ValueError):
    """A path that is not inside the current worktree."""


def main_worktree(cwd: Path) -> Path:
    common = gitutil.common_dir(cwd)
    if common.name != ".git":
        raise UnsupportedRepo(f"bare or unusual repository layout ({common}) is not supported")
    return common.parent


def brain_dir(cwd: Path) -> Path:
    return main_worktree(cwd) / BRAIN_NAME


def worktree_root(cwd: Path) -> Path:
    return gitutil.toplevel(cwd)


def _real(path: Path) -> Path:
    # resolve() follows symlinks (macOS: /var -> /private/var) and works for missing files.
    return Path(os.path.realpath(path))


def rel(path: str | Path, cwd: Path, *, root: Path | None = None) -> str:
    """`path` relative to the worktree root, as a POSIX string. Raises OutsideRepo."""
    root = _real(root if root is not None else worktree_root(cwd))
    p = Path(path)
    if not p.is_absolute():
        p = Path(cwd) / p
    p = _real(p)
    try:
        relative = p.relative_to(root)
    except ValueError as exc:
        raise OutsideRepo(f"{path} is outside the repository {root}") from exc
    return relative.as_posix() if relative.parts else "."


def ensure_excluded(cwd: Path, line: str = EXCLUDE_LINE) -> bool:
    """Append `line` to <git common dir>/info/exclude unless present. True when it was added."""
    exclude = gitutil.common_dir(cwd) / "info" / "exclude"
    exclude.parent.mkdir(parents=True, exist_ok=True)
    text = exclude.read_text(encoding="utf-8") if exclude.exists() else ""
    if line in (existing.strip() for existing in text.splitlines()):
        return False
    if text and not text.endswith("\n"):
        text += "\n"
    exclude.write_text(text + line + "\n", encoding="utf-8")
    return True


def find_brain(cwd: Path) -> Path | None:
    """Fast lookup of the brain folder used by hooks.

    Walks up from `cwd`. A `.es` folder found on the way wins without starting git. Only when a
    `.git` *file* (a linked worktree) is met first does it ask git for the main worktree.
    """
    try:
        current = _real(Path(cwd))
    except OSError:
        return None
    for folder in (current, *current.parents):
        candidate = folder / BRAIN_NAME
        if candidate.is_dir():
            return candidate
        git_entry = folder / ".git"
        if git_entry.is_dir():
            return None
        if git_entry.is_file():
            try:
                brain = brain_dir(folder)
            except (gitutil.GitError, UnsupportedRepo):
                return None
            return brain if brain.is_dir() else None
    return None


def fast_layout(cwd: Path) -> tuple[Path, Path, str] | None:
    """(worktree root, brain folder, branch) without starting git, for the common case of a
    plain repository whose `.git` is a folder next to `.es`. None for every other layout
    (linked worktrees, submodules, missing brain): callers then ask git."""
    try:
        current = _real(Path(cwd))
    except OSError:
        return None
    for folder in (current, *current.parents):
        git_entry = folder / ".git"
        if git_entry.is_file():
            return None
        if git_entry.is_dir():
            brain = folder / BRAIN_NAME
            if not brain.is_dir() or os.environ.get("GIT_DIR") or os.environ.get("GIT_WORK_TREE"):
                return None
            try:
                head = (git_entry / "HEAD").read_text(encoding="utf-8").strip()
            except OSError:
                return None
            if head.startswith("ref: refs/heads/"):
                branch = head[len("ref: refs/heads/") :]
            elif head.startswith("ref: "):
                return None
            else:
                branch = "HEAD"  # detached, as `git rev-parse --abbrev-ref HEAD` says
            return folder, brain, branch
    return None


def brain_exists(cwd: Path) -> bool:
    return find_brain(cwd) is not None
