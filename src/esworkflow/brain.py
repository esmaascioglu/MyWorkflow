"""The brain context: worktree root, branch, config and database connection.

Standard library only (plus `esworkflow` modules that are standard library only): hooks use it.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path

from esworkflow import config as config_mod
from esworkflow import db, gitutil, paths


class NoBrain(RuntimeError):
    """No `.es/` folder for this repository: run `es init` first."""


@dataclass
class Ctx:
    root: Path  # root of the current worktree; files are read from here
    brain: Path  # <main worktree>/.es
    branch: str
    config: config_mod.Config
    conn: sqlite3.Connection

    @property
    def main_root(self) -> Path:
        return self.brain.parent

    def close(self) -> None:
        self.conn.close()


def open_ctx(cwd: Path, *, readonly: bool = False) -> Ctx:
    cwd = Path(cwd)
    root = paths.worktree_root(cwd)
    brain = paths.brain_dir(cwd)
    if not (brain / db.DB_NAME).exists() or not (brain / config_mod.CONFIG_NAME).exists():
        raise NoBrain(f"no brain found in {brain.parent}: run `es init` first")
    cfg = config_mod.load_file(brain / config_mod.CONFIG_NAME)
    conn = db.open_brain_db(brain, readonly=readonly)
    return Ctx(root=root, brain=brain, branch=gitutil.current_branch(root), config=cfg, conn=conn)


@dataclass
class InitResult:
    ctx: Ctx
    messages: list[str]
    stages: dict[str, float]  # stage name -> seconds
    index_report: object
    vault_report: object | None = None
    chunk_report: object | None = None
    graph_stats: dict | None = None


def init_brain(cwd: Path, scopes: list[str] | None = None, *, force: bool = False) -> InitResult:
    """Library function behind `es init`. Safe to run again: it refreshes everything.

    `scopes=None` keeps the scope of an existing config (or uses `.` for a new brain).
    `force` rebuilds the graph from scratch (clears the parse cache).
    """
    import dataclasses
    import time

    from esworkflow.graph.index import full_index

    cwd = Path(cwd)
    root = paths.worktree_root(cwd)
    brain = paths.brain_dir(cwd)
    messages: list[str] = []
    db.create_brain_folder(brain)
    (brain / "logs").mkdir(mode=0o700, exist_ok=True)
    if paths.ensure_excluded(cwd):
        messages.append(f"added {paths.EXCLUDE_LINE} to {gitutil.common_dir(cwd)}/info/exclude")

    cfg_path = brain / config_mod.CONFIG_NAME
    if cfg_path.exists():
        cfg = config_mod.load_file(cfg_path)
        if scopes:
            fresh, notes = config_mod.default_config(brain.parent, scopes)
            cfg = dataclasses.replace(cfg, scope=fresh.scope, source_roots=fresh.source_roots)
            messages += notes
    else:
        cfg, notes = config_mod.default_config(brain.parent, scopes)
        messages += notes
    config_mod.save_file(cfg_path, cfg)

    conn = db.open_brain_db(brain)
    ctx = Ctx(root=root, brain=brain, branch=gitutil.current_branch(root), config=cfg, conn=conn)
    stages: dict[str, float] = {}

    t0 = time.perf_counter()
    if force:
        with db.transaction(conn):
            conn.execute("DELETE FROM files WHERE branch = ?", (ctx.branch,))
    report = full_index(ctx)
    stages["graph"] = time.perf_counter() - t0
    return InitResult(ctx=ctx, messages=messages, stages=stages, index_report=report)
