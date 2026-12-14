"""Thin wrappers around the `git` program. Every function takes the working directory."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import subprocess


class GitError(RuntimeError):
    """git failed for a reason other than "not a repository"."""


class NotAGitRepo(GitError):
    """The directory is not inside a git repository."""


def _run(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[bytes]:
    import subprocess  # lazy: hooks often never start git

    try:
        proc = subprocess.run(["git", *args], cwd=cwd, capture_output=True, check=False)
    except FileNotFoundError as exc:  # git missing, or cwd missing
        if not Path(cwd).exists():
            raise NotAGitRepo(f"{cwd} does not exist") from exc
        raise GitError("git is not installed or not on PATH") from exc
    if check and proc.returncode != 0:
        err = proc.stderr.decode("utf-8", "replace").strip()
        if "not a git repository" in err.lower():
            raise NotAGitRepo(err)
        raise GitError(f"git {' '.join(args)} failed: {err}")
    return proc


def _out(cwd: Path, *args: str) -> str:
    return _run(cwd, *args).stdout.decode("utf-8", "replace").strip()


def _lines(cwd: Path, *args: str) -> list[str]:
    text = _run(cwd, *args).stdout.decode("utf-8", "replace")
    return [line for line in text.splitlines() if line]


def toplevel(cwd: Path) -> Path:
    return Path(_out(cwd, "rev-parse", "--show-toplevel"))


def common_dir(cwd: Path) -> Path:
    return Path(_out(cwd, "rev-parse", "--path-format=absolute", "--git-common-dir"))


def current_branch(cwd: Path) -> str:
    proc = _run(cwd, "rev-parse", "--abbrev-ref", "HEAD", check=False)
    if proc.returncode == 0:
        return proc.stdout.decode().strip()
    # A repository without commits: HEAD points to an unborn branch.
    proc = _run(cwd, "symbolic-ref", "--short", "HEAD", check=False)
    if proc.returncode == 0:
        return proc.stdout.decode().strip()
    _out(cwd, "rev-parse", "--git-dir")  # raises NotAGitRepo when appropriate
    return "HEAD"


def head_sha(cwd: Path) -> str | None:
    proc = _run(cwd, "rev-parse", "--verify", "--quiet", "HEAD", check=False)
    if proc.returncode != 0:
        _out(cwd, "rev-parse", "--git-dir")  # raises NotAGitRepo when appropriate
        return None
    return proc.stdout.decode().strip()


def changed_files(cwd: Path, ref: str = "HEAD") -> list[str]:
    """Repo-relative paths that differ from `ref`, plus untracked files that are not ignored."""
    root = toplevel(cwd)
    if ref == "HEAD" and head_sha(root) is None:
        tracked = _lines(root, "ls-files")
    else:
        tracked = _lines(root, "diff", "--name-only", ref)
    untracked = _lines(root, "ls-files", "--others", "--exclude-standard", "--full-name")
    return sorted(set(tracked) | set(untracked))


def show_file(cwd: Path, ref: str, path: str) -> str | None:
    """Text of `path` at `ref`, or None when the file does not exist there."""
    proc = _run(toplevel(cwd), "show", f"{ref}:{path}", check=False)
    if proc.returncode != 0:
        return None
    return proc.stdout.decode("utf-8", "replace")


def staged_files(cwd: Path) -> list[str]:
    return _lines(toplevel(cwd), "diff", "--cached", "--name-only")


def last_commit_info(cwd: Path) -> str | None:
    """'name|date|subject' of the last commit, or None in a repository without commits."""
    proc = _run(cwd, "log", "-1", "--format=%an|%cI|%s", check=False)
    if proc.returncode != 0:
        return None
    return proc.stdout.decode("utf-8", "replace").strip() or None


def head_and_info(cwd: Path) -> tuple[str | None, str | None]:
    """`head_sha` and `last_commit_info` with one git call (the edit hooks' snapshots)."""
    proc = _run(cwd, "log", "-1", "--format=%H%x00%an|%cI|%s", check=False)
    if proc.returncode != 0:
        return head_sha(cwd), None  # no commit yet (or not a repository: raises there)
    sha, _, info = proc.stdout.decode("utf-8", "replace").strip().partition("\x00")
    return (sha or None), (info or None)


def is_dirty(cwd: Path, paths: list[str] | None = None) -> bool:
    """True when tracked files (optionally limited to `paths`) differ from HEAD."""
    root = toplevel(cwd)
    if head_sha(root) is None:
        return True
    args = ["diff", "--quiet", "HEAD"]
    if paths:
        args += ["--", *paths]
    return _run(root, *args, check=False).returncode != 0


def config_get(cwd: Path, key: str) -> str | None:
    proc = _run(cwd, "config", "--get", key, check=False)
    if proc.returncode != 0:
        return None
    return proc.stdout.decode().strip() or None


def default_branch(cwd: Path) -> str:
    """The repository's default branch: origin's HEAD, else `main` or `master` when present,
    else the current branch."""
    proc = _run(cwd, "symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD", check=False)
    if proc.returncode == 0:
        name = proc.stdout.decode().strip()
        return name.split("/", 1)[1] if "/" in name else name
    for name in ("main", "master"):
        if (
            _run(
                cwd, "rev-parse", "--verify", "--quiet", f"refs/heads/{name}", check=False
            ).returncode
            == 0
        ):
            return name
    return current_branch(cwd)
