"""`es backup`: copy the brain outside the repository, list the copies, restore one.

The database is copied with the SQLite online backup API, so a session that writes at the same
time does not corrupt the copy. `config.toml`, `vault/` and `evals/` are copied as files.
`logs/`, `run/` and `adapters/` are not: they are rebuilt (adapters by `es setup` after a
restore). A backup holds source code, so folders are 0700 and files 0600.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from esworkflow import db, paths

BACKUPS_HOME = ".es-backups"
INFO = "backup.json"
COPIED = ("config.toml", "vault", "evals")
KEEP = 5
NOTICE = (
    "A backup contains your source code (in the database and the notes). It is stored with "
    "owner-only permissions (folders 0700, files 0600); protect it like the repository."
)
COUNTED = ("nodes", "notes", "mistakes", "docs", "chunks", "handoffs", "sessions")


class BackupError(RuntimeError):
    pass


@dataclass
class BackupResult:
    path: Path
    removed: list[Path] = field(default_factory=list)  # older backups deleted by rotation
    first: bool = False  # the first backup in this folder: show the notice


def default_root(main_worktree: Path, home: Path | None = None) -> Path:
    """`~/.es-backups/<repo folder name>-<first 8 hex of sha1(main worktree path)>/`."""
    digest = hashlib.sha1(str(main_worktree).encode("utf-8")).hexdigest()[:8]
    return (home or Path.home()) / BACKUPS_HOME / f"{main_worktree.name}-{digest}"


def _stamp(now: datetime | None = None) -> str:
    return (now or datetime.now(UTC)).strftime("%Y%m%dT%H%M%SZ")


def _protect(path: Path) -> None:
    """0700 for folders and 0600 for files, below and including `path`."""
    if path.is_file():
        os.chmod(path, 0o600)
        return
    os.chmod(path, 0o700)
    for folder, dirs, files in os.walk(path):
        for name in dirs:
            os.chmod(Path(folder) / name, 0o700)
        for name in files:
            os.chmod(Path(folder) / name, 0o600)


def _mkdir_private(path: Path) -> None:
    for parent in reversed([path, *path.parents]):
        if not parent.exists():
            parent.mkdir(mode=0o700)


def counts(conn: sqlite3.Connection) -> dict[str, int]:
    return {t: conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in COUNTED}


def copy_database(source: Path, target: Path) -> None:
    """Online backup into a single file (rollback journal, no -wal side file)."""
    src = sqlite3.connect(f"file:{source}?mode=ro", uri=True, timeout=30)
    dst = sqlite3.connect(target)
    try:
        src.backup(dst)
        dst.execute("PRAGMA journal_mode=DELETE")
    finally:
        dst.close()
        src.close()
    os.chmod(target, 0o600)


def list_backups(root: Path) -> list[dict]:
    """Backups in `root`, newest first, with their info."""
    out = []
    if not root.is_dir():
        return out
    for folder in sorted(root.iterdir(), reverse=True):
        info = folder / INFO
        if folder.is_dir() and info.is_file():
            try:
                data = json.loads(info.read_text(encoding="utf-8"))
            except ValueError:
                data = {}
            size = sum(f.stat().st_size for f in folder.rglob("*") if f.is_file())
            out.append({"path": folder, "size": size, **data})
    return out


def rotate(root: Path, keep: int) -> list[Path]:
    """Delete all but the newest `keep` backups. Only folders with a backup.json are touched."""
    removed = []
    for entry in list_backups(root)[max(keep, 1) :]:
        shutil.rmtree(entry["path"])
        removed.append(entry["path"])
    return removed


def clients(ctx) -> list[str]:
    from esworkflow.adapters.claude_setup import is_set_up
    from esworkflow.adapters.codex_setup import has_codex_entry

    return [c for c, on in (("claude", is_set_up(ctx)), ("codex", has_codex_entry(ctx))) if on]


def make_backup(
    ctx, to: Path | None = None, keep: int = KEEP, *, now: datetime | None = None
) -> BackupResult:
    brain = ctx.brain
    root = Path(to).expanduser() if to else default_root(brain.parent)
    first = not list_backups(root)
    target = root / _stamp(now)
    if target.exists():
        raise BackupError(f"{target} already exists")
    _mkdir_private(target)
    copy_database(brain / db.DB_NAME, target / db.DB_NAME)
    for name in COPIED:
        source = brain / name
        if source.is_dir():
            shutil.copytree(source, target / name, copy_function=shutil.copyfile)
        elif source.is_file():
            shutil.copyfile(source, target / name)
    copy = sqlite3.connect(target / db.DB_NAME)
    try:
        info = {
            "created_at": (now or datetime.now(UTC)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "main_worktree": str(brain.parent),
            "schema_version": int(
                copy.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()[0]
            ),
            "clients": clients(ctx),
            "counts": counts(copy),
        }
    finally:
        copy.close()
    (target / INFO).write_text(json.dumps(info, indent=2) + "\n", encoding="utf-8")
    _protect(target)
    return BackupResult(target, rotate(root, keep), first)


@dataclass
class RestoreResult:
    brain: Path
    clients: list[str]
    counts: dict[str, int]
    safety_backup: Path | None = None
    messages: list[str] = field(default_factory=list)


def restore(cwd: Path, source: Path, *, force: bool = False, setup=None) -> RestoreResult:
    """Restore a backup folder into the main worktree of `cwd`. An existing `.es/` is only
    replaced with `force`, and then only after a backup of it was made."""
    source = Path(source).expanduser()
    info_path = source / INFO
    if not info_path.is_file() or not (source / db.DB_NAME).is_file():
        raise BackupError(f"{source} is not an es backup (no {INFO} or {db.DB_NAME})")
    info = json.loads(info_path.read_text(encoding="utf-8"))
    brain = paths.brain_dir(cwd)
    safety = None
    if brain.exists():
        if not force:
            raise BackupError(f"{brain} exists: use --force to replace it (it is backed up first)")
        from esworkflow import jobs
        from esworkflow.brain import open_ctx

        ctx = open_ctx(cwd)
        try:
            jobs.stop_worker(ctx)
            safety = make_backup(ctx, keep=10_000).path
        finally:
            ctx.close()
        shutil.rmtree(brain)
    db.create_brain_folder(brain)
    shutil.copyfile(source / db.DB_NAME, brain / db.DB_NAME)
    os.chmod(brain / db.DB_NAME, 0o600)
    for name in COPIED:
        item = source / name
        if item.is_dir():
            shutil.copytree(item, brain / name, copy_function=shutil.copyfile)
        elif item.is_file():
            shutil.copyfile(item, brain / name)
    for name in ("logs", "run"):
        (brain / name).mkdir(mode=0o700, exist_ok=True)
    _protect(brain)
    result = RestoreResult(brain, list(info.get("clients") or []), {}, safety)
    if paths.ensure_excluded(cwd):
        from esworkflow.adapters.skills import record_exclude

        record_exclude(brain, paths.EXCLUDE_LINE)
    from esworkflow.brain import open_ctx

    ctx = open_ctx(cwd)  # migrates the copy to the current schema
    try:
        result.counts = counts(ctx.conn)
        result.messages += (setup or run_setup)(ctx, result.clients)
    finally:
        ctx.close()
    return result


def run_setup(ctx, wanted: list[str]) -> list[str]:
    """`es setup` for the clients the backup was made with."""
    from esworkflow.adapters import skills
    from esworkflow.adapters.claude_setup import setup_claude
    from esworkflow.adapters.codex_setup import setup_codex

    out = []
    if "claude" in wanted:
        setup_claude(ctx)
        skills.install_skills(ctx, "claude")
        out.append("set up claude (es cc)")
    if "codex" in wanted:
        setup_codex(ctx)
        out.append("set up codex: trust the hooks again in Codex (/hooks)")
    return out
