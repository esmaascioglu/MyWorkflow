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


def open_ctx(cwd: Path, *, readonly: bool = False, fast: bool = False) -> Ctx:
    """`fast=True` (hooks) reads the layout from the `.git` folder when it can, which saves
    three git processes; any unusual layout falls back to git."""
    cwd = Path(cwd)
    layout = paths.fast_layout(cwd) if fast else None
    if layout is not None:
        root, brain, branch = layout
    else:
        root = paths.worktree_root(cwd)
        brain = paths.brain_dir(cwd)
        branch = None
    if not (brain / db.DB_NAME).exists() or not (brain / config_mod.CONFIG_NAME).exists():
        raise NoBrain(f"no brain found in {brain.parent}: run `es init` first")
    cfg = config_mod.load_file(brain / config_mod.CONFIG_NAME)
    conn = db.open_brain_db(brain, readonly=readonly)
    if branch is None:
        branch = gitutil.current_branch(root)
    return Ctx(root=root, brain=brain, branch=branch, config=cfg, conn=conn)


@dataclass
class InitResult:
    ctx: Ctx
    messages: list[str]
    stages: dict[str, float]  # stage name -> seconds
    index_report: object
    vault_report: object | None = None
    chunk_report: object | None = None
    graph_stats: dict | None = None


def detect_languages(ctx) -> tuple[tuple[str, ...], list[str]]:
    """The languages `es init` enables: always Python, plus each other language that has files
    in the scope and whose parser is installed. A language with files but without its parser
    gives one hint per install command."""
    from esworkflow.graph.index import scan
    from esworkflow.graph.lang import REGISTRY

    found = scan(ctx).by_language
    names = ["python"]
    missing: dict[str, list[str]] = {}
    for name in sorted(found):
        language = REGISTRY[name]
        if name == "python":
            continue
        if language.available():
            names.append(name)
        elif language.install_hint:
            missing.setdefault(language.install_hint, []).append(name)
    notes = [
        f"found {' and '.join(langs)} files, not indexed: their parser is not installed. "
        f"Install it with: {hint}, then run es init again"
        for hint, langs in sorted(missing.items())
    ]
    if len(names) > 1:
        notes.append(f"languages: {', '.join(names)}")
    return tuple(names), notes


def _settle_languages(ctx, cfg, created: bool):
    """`[project] languages` (and the excludes added since sprint 4) for `es init`.

    A new config, or one written before sprint 5 (no `languages`), gets the detected languages.
    An older config also gets `ADDED_EXCLUDE`, not the whole default list. Otherwise the
    languages stay as written, except that a language the last walk skipped because its parser
    was missing, and whose parser is installed now, is added: that is what the install hint of
    the first run promised. A language removed while its parser was installed is never skipped,
    so it stays removed. Returns (config, changed `[project]` keys, messages)."""
    import dataclasses

    from esworkflow.graph.index import skipped_files
    from esworkflow.graph.lang import REGISTRY

    if "languages" not in cfg.raw.get("project", {}):
        changed = ["languages"]
        if not created:
            exclude = tuple(dict.fromkeys([*cfg.exclude, *config_mod.ADDED_EXCLUDE]))
            if exclude != cfg.exclude:
                changed.append("exclude")
            ctx.config = cfg = dataclasses.replace(cfg, exclude=exclude)
        languages, notes = detect_languages(ctx)
        return dataclasses.replace(cfg, languages=languages), changed, notes
    added = [
        name
        for name in sorted(skipped_files(ctx))
        if name in REGISTRY and name not in cfg.languages and REGISTRY[name].available()
    ]
    if not added:
        return cfg, [], []
    cfg = dataclasses.replace(cfg, languages=(*cfg.languages, *added))
    note = f"languages: added {', '.join(added)} (their parser is installed now)"
    return cfg, ["languages"], [note]


def _update_project(path: Path, cfg, keys: list[str]) -> None:
    """Write the changed `[project]` keys into an existing config by editing its text, so the
    developer's comments survive; a rewrite only when the text edit fails."""
    try:
        for key in keys:
            config_mod.set_value(path, "project", key, list(getattr(cfg, key)))
        written = config_mod.load_file(path)
        if any(getattr(written, key) != getattr(cfg, key) for key in keys):
            raise ValueError("the edited config does not hold the new values")
    except (ValueError, OSError):
        config_mod.save_file(path, cfg)


def init_brain(cwd: Path, scopes: list[str] | None = None, *, force: bool = False) -> InitResult:
    """Library function behind `es init`. Safe to run again: it refreshes everything.

    `scopes=None` keeps the scope of an existing config (or uses `.` for a new brain).
    `force` rebuilds the graph from scratch (clears the parse cache).
    """
    import dataclasses
    import time

    from esworkflow.graph.export import export_graph
    from esworkflow.graph.index import full_index
    from esworkflow.search.fts import rebuild_chunks
    from esworkflow.timeutil import utc_now
    from esworkflow.vault.skeleton import write_skeleton
    from esworkflow.vault.sync import sync_vault

    started_at = utc_now()
    cwd = Path(cwd)
    root = paths.worktree_root(cwd)
    brain = paths.brain_dir(cwd)
    messages: list[str] = []
    db.create_brain_folder(brain)
    (brain / "logs").mkdir(mode=0o700, exist_ok=True)
    if paths.ensure_excluded(cwd):
        from esworkflow.adapters.skills import record_exclude

        record_exclude(brain, paths.EXCLUDE_LINE)
        messages.append(f"added {paths.EXCLUDE_LINE} to {gitutil.common_dir(cwd)}/info/exclude")

    cfg_path = brain / config_mod.CONFIG_NAME
    if cfg_path.exists():
        cfg = config_mod.load_file(cfg_path)
        if scopes:
            fresh, notes = config_mod.default_config(brain.parent, scopes)
            if (fresh.scope, fresh.source_roots) != (cfg.scope, cfg.source_roots):
                cfg = dataclasses.replace(cfg, scope=fresh.scope, source_roots=fresh.source_roots)
                config_mod.save_file(cfg_path, cfg)
            messages += notes
    created = not cfg_path.exists()
    if created:
        cfg, notes = config_mod.default_config(brain.parent, scopes)
        messages += notes

    conn = db.open_brain_db(brain)
    ctx = Ctx(root=root, brain=brain, branch=gitutil.current_branch(root), config=cfg, conn=conn)
    cfg, changed, notes = _settle_languages(ctx, cfg, created)
    messages += notes
    if created:
        # written once, with the optional sections as comments
        config_mod.save_file(cfg_path, cfg, with_optional=True)
    elif changed:
        _update_project(cfg_path, cfg, changed)
    ctx.config = config_mod.load_file(cfg_path)
    stages: dict[str, float] = {}

    t0 = time.perf_counter()
    if force:
        with db.transaction(conn):
            conn.execute("DELETE FROM files WHERE branch = ?", (ctx.branch,))
            conn.execute("DELETE FROM pass1_cache WHERE branch = ?", (ctx.branch,))
    report = full_index(ctx)
    graph_stats = export_graph(ctx, graph_json_path(ctx))
    stages["graph"] = time.perf_counter() - t0

    t0 = time.perf_counter()
    vault_report = write_skeleton(ctx)
    sync_vault(ctx)
    stages["skeleton"] = time.perf_counter() - t0

    t0 = time.perf_counter()
    chunk_report = rebuild_chunks(ctx)
    stages["chunks"] = time.perf_counter() - t0
    write_init_timings(ctx, stages, started_at)
    queue_background(ctx)
    return InitResult(
        ctx=ctx,
        messages=messages,
        stages=stages,
        index_report=report,
        vault_report=vault_report,
        chunk_report=chunk_report,
        graph_stats=graph_stats,
    )


def graph_json_path(ctx: Ctx) -> Path:
    return ctx.brain / "vault" / "_graph" / "graph.json"


def clear_for_rebuild(ctx: Ctx, *, drop_caches: bool = False) -> None:
    """`es index --rebuild`: clear the parse cache, the card cache and the vectors (rebuilt
    from `embed_cache` without model calls). `drop_caches` also clears the embedding, query
    embedding and enrichment caches."""
    with db.transaction(ctx.conn):
        ctx.conn.execute("DELETE FROM files WHERE branch = ?", (ctx.branch,))
        ctx.conn.execute("DELETE FROM pass1_cache WHERE branch = ?", (ctx.branch,))
        ctx.conn.execute("DELETE FROM card_cache")
        ctx.conn.execute("DELETE FROM chunk_vectors")
        if drop_caches:
            ctx.conn.execute("DELETE FROM embed_cache")
            ctx.conn.execute("DELETE FROM enrich_cache")
            ctx.conn.execute("DELETE FROM query_cache")
    rows = ctx.conn.execute("SELECT model_key, dim, table_name FROM embed_models").fetchall()
    if not rows:
        return
    try:
        from esworkflow.embed import store

        store.enable(ctx.conn)
    except Exception:  # noqa: BLE001 - without vectors there is nothing to clear
        return
    for row in rows:
        store.drop_table(ctx.conn, row["table_name"])
        store.ensure_table(ctx.conn, row["model_key"], row["dim"])
    with db.transaction(ctx.conn):
        ctx.conn.execute("UPDATE embed_models SET status = 'building'")


def refresh(ctx: Ctx, *, rebuild: bool = False, drop_caches: bool = False):
    """Library function behind `es index`: catch up with git, then refresh notes and chunks."""
    from esworkflow.graph.export import export_graph, graph_is_current
    from esworkflow.graph.index import full_index, sync_with_git
    from esworkflow.search.fts import rebuild_chunks
    from esworkflow.vault.skeleton import write_skeleton
    from esworkflow.vault.sync import sync_vault

    sync_vault(ctx)
    if rebuild:
        clear_for_rebuild(ctx, drop_caches=drop_caches)
        report = full_index(ctx)
    else:
        report = sync_with_git(ctx)
    unchanged = not (rebuild or report.added or report.modified or report.deleted)
    stats = (unchanged and graph_is_current(ctx, graph_json_path(ctx))) or export_graph(
        ctx, graph_json_path(ctx)
    )
    vault_report = write_skeleton(ctx)
    sync_vault(ctx)  # records the mtimes of the notes the skeleton just wrote
    chunk_report = rebuild_chunks(ctx)
    queue_background(ctx)
    return report, vault_report, chunk_report, stats


INIT_TIMINGS = "init_timings"


def write_init_timings(ctx: Ctx, stages: dict[str, float], started_at: str) -> None:
    """Stage seconds of the last `es init` in `meta.init_timings`. `embeddings` stays null until
    the background worker has embedded every chunk (or forever when no model is configured)."""
    import json

    value = {"started_at": started_at, **{k: round(v, 3) for k, v in stages.items()}}
    value["embeddings"] = None
    with db.transaction(ctx.conn):
        ctx.conn.execute(
            "INSERT INTO meta(key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (INIT_TIMINGS, json.dumps(value)),
        )


def read_init_timings(ctx: Ctx) -> dict | None:
    import json

    row = ctx.conn.execute("SELECT value FROM meta WHERE key = ?", (INIT_TIMINGS,)).fetchone()
    try:
        return json.loads(row[0]) if row else None
    except ValueError:
        return None


def record_embeddings_complete(ctx: Ctx) -> None:
    """Called by the worker when every chunk has its vectors: the seconds from the start of the
    last `es init` until now, written once."""
    import json
    from datetime import UTC, datetime

    timings = read_init_timings(ctx)
    if not timings or timings.get("embeddings") is not None:
        return
    started = datetime.strptime(timings["started_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    timings["embeddings"] = round((datetime.now(UTC) - started).total_seconds(), 1)
    with db.transaction(ctx.conn):
        ctx.conn.execute(
            "UPDATE meta SET value = ? WHERE key = ?", (json.dumps(timings), INIT_TIMINGS)
        )


def queue_background(ctx: Ctx) -> int | None:
    """Queue the embedding job (when a model is active) and start the background worker.
    Returns the worker's pid when one was started."""
    from esworkflow import jobs

    if ctx.config.embed_roles:
        jobs.enqueue(ctx, "embed", "all")
        jobs.enqueue(ctx, "cards", "all")
    if ctx.config.enrich_enabled:
        jobs.enqueue(ctx, "enrich", "all")
    return jobs.start_background(ctx)
