"""Store the graph, keep its history and refresh it cheaply.

A full index and an incremental index run the same algorithm: hash every candidate file, parse
only the files whose hash changed (the parse cache), then update node versions and edges in one
transaction. Unchanged nodes keep their versions; a node that only moved is updated in place.
"""

from __future__ import annotations

import hashlib
import os
import posixpath
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from esworkflow import db, gitutil, globs
from esworkflow.graph import pass1_cache
from esworkflow.graph.lang import (
    HOOK_PARSE_LIMIT_MS,
    INDEX_PARSE_LIMIT_MS,
    PARSER_UNAVAILABLE,
    REGISTRY,
    assign_module_ids,
    enabled_language_for,
    extension_of,
    family_of,
    family_resolver,
    group_by_family,
    language_for,
)
from esworkflow.graph.lang.python.resolve import Resolution
from esworkflow.graph.lang.typescript.tsconfig import CONFIG_NAMES
from esworkflow.graph.model import UNRESOLVED_PREFIX, Edge, Node, ParsedFile
from esworkflow.graph.scope import in_scope, path_in_scope
from esworkflow.timeutil import utc_now


@dataclass
class IndexReport:
    files_seen: int = 0
    files_parsed: int = 0
    cache_hits: int = 0
    nodes_added: int = 0
    nodes_modified: int = 0
    nodes_deleted: int = 0
    edges_total: int = 0
    unresolved_edges: int = 0
    collisions: int = 0
    syntax_errors: int = 0
    duration_ms: float = 0.0
    snapshot_id: int | None = None
    files_deleted: int = 0
    added: list[str] = field(default_factory=list)
    modified: list[str] = field(default_factory=list)
    deleted: list[str] = field(default_factory=list)
    errors: dict[str, str] = field(default_factory=dict)
    skipped: dict[str, int] = field(default_factory=dict)  # language -> files whose parser is
    # not installed (counted by full walks: `es init`, `es index`)
    notes: list[str] = field(default_factory=list)  # one line each, for the report

    @property
    def changed(self) -> bool:
        return self.snapshot_id is not None


def file_hash(data: bytes) -> str:
    return "sha1:" + hashlib.sha1(data).hexdigest()


# ---- which files belong to the index ------------------------------------------------------


@dataclass
class Scan:
    files: list[str]  # files to index: enabled languages whose parser is installed
    by_language: dict[str, int]  # every source file of a registered language under the scope
    configs: list[str] = field(default_factory=list)  # tsconfig.json / jsconfig.json files

    @property
    def skipped(self) -> dict[str, int]:
        """Files of languages whose parser is not installed, enabled or not."""
        return {
            name: n
            for name, n in sorted(self.by_language.items())
            if name in REGISTRY and not REGISTRY[name].available()
        }


def scan(ctx) -> Scan:
    """One walk over the scope: the files to index, and every source file by language."""
    files: list[str] = []
    counts: dict[str, int] = {}
    configs: list[str] = []
    wanted = {ext for lang in REGISTRY.values() for ext in lang.extensions}
    for rel in _walk(ctx, wanted, CONFIG_NAMES):
        if rel.rsplit("/", 1)[-1] in CONFIG_NAMES:
            if not any(globs.match(rel, pattern) for pattern in ctx.config.exclude):
                configs.append(rel)
            continue
        language = language_for(rel)
        if language is None or not path_in_scope(ctx, rel):
            continue
        counts[language.name] = counts.get(language.name, 0) + 1
        if in_scope(ctx, rel):
            files.append(rel)
    return Scan(files=files, by_language=counts, configs=configs)


def collect_files(ctx) -> list[str]:
    """Files of the enabled languages under the scope, minus the exclude patterns.
    Repo-relative POSIX paths."""
    wanted = {ext for lang in _enabled(ctx) for ext in lang.extensions}
    return [rel for rel in _walk(ctx, wanted) if in_scope(ctx, rel)]


def _walk(ctx, wanted: set[str], names=()) -> list[str]:
    """Files with one of the `wanted` extensions (or one of the file `names`) under the scope
    folders, sorted; excluded folders are not entered."""
    found: set[str] = set()
    root = ctx.root
    for scope in ctx.config.scope:
        top = root if scope == "." else root / scope
        if not top.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(top):
            rel_dir = Path(dirpath).relative_to(root).as_posix()
            rel_dir = "" if rel_dir == "." else rel_dir + "/"
            keep = []
            for name in dirnames:
                if name in (".git", ".es") or _folder_excluded(f"{rel_dir}{name}", ctx):
                    continue
                keep.append(name)
            dirnames[:] = sorted(keep)
            for name in filenames:
                if extension_of(name) in wanted or name in names:
                    found.add(rel_dir + name)
    return sorted(found)


# Made-up names under a folder. Control characters appear in no pattern, so a pattern matches
# these only through wildcards that cover every file of the folder (`**/node_modules/**`,
# `legacy/*`), never through an extension or a name (`**/legacy/*.py`, `**/*.d.ts`).
_FOLDER_PROBES = ("\x01", "\x01\x02/\x03\x04\x05\x06\x07\x08.\x0e\x0f")


def _folder_excluded(rel_dir: str, ctx) -> bool:
    """True when the exclude patterns leave out every file under the folder, so the walk
    need not enter it. Only saves time: every file is still checked on its own."""
    return any(
        all(globs.match(f"{rel_dir}/{probe}", pattern) for probe in _FOLDER_PROBES)
        for pattern in ctx.config.exclude
    )


def _enabled(ctx):
    from esworkflow.graph.lang import enabled

    return enabled(ctx)


def _base_module_id(ctx, rel_path: str) -> str:
    language = language_for(rel_path)
    if language is None:  # not a source file: the Python rule, as before the registry
        language = language_for("x.py")
    return language.module_id(rel_path, ctx.config.source_roots, ctx.config.scope)


def _is_python(rel_path: str) -> bool:
    language = language_for(rel_path)
    return language is None or language.name == "python"


def module_ids(ctx, extra=(), gone=()) -> dict[str, str]:
    """Final module ids of every file of the branch (stored files plus `extra`, minus `gone`),
    after the collision rule of `lang.assign_module_ids`."""
    rows = ctx.conn.execute("SELECT path FROM files WHERE branch = ?", (ctx.branch,)).fetchall()
    paths = ({r["path"] for r in rows} | set(extra)) - set(gone)
    base = {p: _base_module_id(ctx, p) for p in paths if language_for(p) is not None}
    return assign_module_ids(base)


def module_id(ctx, rel_path: str, ids: dict[str, str] | None = None) -> str:
    """The module id of a file. Python ids depend on the path alone; other languages also on
    the files they could collide with (`ids` from `module_ids`, computed when not given)."""
    if _is_python(rel_path):
        return _base_module_id(ctx, rel_path)
    if ids is None or rel_path not in ids:
        ids = module_ids(ctx, [rel_path])
    return ids[rel_path]


def parse_text(
    ctx, source: bytes | str, rel_path: str, ids=None, *, limit_ms: int = INDEX_PARSE_LIMIT_MS
) -> ParsedFile:
    """Parse a file's bytes or text with its language's adapter (`limit_ms` per file for
    parsers that have a time limit)."""
    language = enabled_language_for(ctx, rel_path) or language_for(rel_path)
    mod = module_id(ctx, rel_path, ids)
    if language is None:
        return ParsedFile(rel_path, mod, [], [], f"no language for {rel_path}")
    return language.parse(source, rel_path, mod, limit_ms=limit_ms)


@dataclass
class FamilyResolution(Resolution):
    external_language: dict[str, str] = field(default_factory=dict)  # external id -> family


class LazyKinds(dict):
    """id -> (kind, language) of the branch after pass 1: the re-parsed files' nodes are held
    here, every other id is read from the database when asked (an index lookup). Large
    repositories pay per lookup instead of loading every id (the post-edit hook budget).
    `materialize` gives the whole mapping, for resolvers that need to iterate it."""

    def __init__(self, ctx, gone: set[str]):
        super().__init__()
        self.ctx = ctx
        self.gone = gone  # ids of re-parsed or deleted files that are not in the overlay
        self.looked_up: dict[str, tuple[str, str] | None] = {}

    def _lookup(self, node_id):
        if dict.__contains__(self, node_id):
            return dict.__getitem__(self, node_id)
        if node_id in self.gone:
            return None
        if node_id not in self.looked_up:
            row = self.ctx.conn.execute(
                "SELECT n.kind, n.language FROM node_versions nv JOIN nodes n "
                "ON n.id = nv.node_id WHERE nv.branch = ? AND nv.node_id = ? "
                "AND nv.valid_to IS NULL",
                (self.ctx.branch, node_id),
            ).fetchone()
            self.looked_up[node_id] = (row[0], row[1]) if row else None
        return self.looked_up[node_id]

    def __contains__(self, node_id) -> bool:
        return self._lookup(node_id) is not None

    def __getitem__(self, node_id):
        found = self._lookup(node_id)
        if found is None:
            raise KeyError(node_id)
        return found

    def get(self, node_id, default=None):
        found = self._lookup(node_id)
        return default if found is None else found

    def materialize(self) -> dict[str, tuple[str, str]]:
        whole = {k: v for k, v in current_kinds(self.ctx).items() if k not in self.gone}
        whole.update(dict(self.items()))
        return whole

    def family(self, family: str) -> FamilyKinds:
        return FamilyKinds(self, family)


class FamilyKinds:
    """id -> kind of one language family, over `LazyKinds` (lookups only, no iteration)."""

    def __init__(self, kinds: LazyKinds, family: str):
        self.kinds = kinds
        self.family_name = family

    def get(self, node_id, default=None):
        found = self.kinds.get(node_id)
        if found is None or family_of(found[1]) != self.family_name:
            return default
        return found[0]

    def __contains__(self, node_id) -> bool:
        return self.get(node_id) is not None

    def __getitem__(self, node_id):
        found = self.get(node_id)
        if found is None:
            raise KeyError(node_id)
        return found


# Families whose resolver only looks ids up (never iterates them): they get `FamilyKinds`.
LOOKUP_ONLY_FAMILIES = ("typescript",)


def _known_for(known, family: str):
    """The known ids of one language family. `known` maps id -> (kind, language), or id ->
    kind / a set (callers that hold one family only)."""
    if isinstance(known, LazyKinds):
        if family in LOOKUP_ONLY_FAMILIES:
            return known.family(family)
        known = known.materialize()
    if isinstance(known, dict) and known and isinstance(next(iter(known.values())), tuple):
        return {i: kind for i, (kind, language) in known.items() if family_of(language) == family}
    return known


def _drop_foreign_externals(part, known, family: str) -> None:
    """An external id of one family that is an internal node of another family (a Python
    `import src.money` while `src/money.ts` is indexed) would make the edge point into the other
    language, because both share the id. Such targets become `unresolved:` instead."""
    if not isinstance(known, LazyKinds) and not (
        isinstance(known, dict) and known and isinstance(next(iter(known.values())), tuple)
    ):
        return
    foreign = {
        node_id
        for node_id in part.external
        if node_id in known and family_of(known[node_id][1]) != family
    }
    if not foreign:
        return
    from esworkflow.graph.lang.python.resolve import unresolved_id

    edges, counts = [], {}
    for edge in part.edges:
        target = edge.target
        if target in foreign:
            target = unresolved_id(target)
            part.unresolved.add(target)
        key = (edge.source, target, edge.type)
        counts[key] = counts.get(key, -1) + 1
        edges.append(Edge(edge.source, target, edge.type, counts[key], edge.path, edge.line))
    part.edges[:] = edges
    for node_id in foreign:
        del part.external[node_id]


def resolve_full(
    parsed: list[ParsedFile], known, *, lookup_module=None, **options
) -> FamilyResolution:
    """Resolve each language family with its own resolver and merge the results. A resolver
    sees only the ids and the files of its own family, so no edge joins two families. `options`
    go to every resolver (`module_paths`, `aliases`); each takes what it needs."""
    out = FamilyResolution(edges=[])
    for family, files in group_by_family(parsed).items():
        lookup = None
        if lookup_module is not None:

            def lookup(mod_id, _family=family):
                pf = lookup_module(mod_id)
                return pf if pf is not None and family_of(pf.language) == _family else None

        part = family_resolver(family)(
            files, _known_for(known, family), lookup_module=lookup, **options
        )
        _drop_foreign_externals(part, known, family)
        out.edges.extend(part.edges)
        out.external.update(part.external)
        out.unresolved.update(part.unresolved)
        out.external_language.update({node_id: family for node_id in part.external})
    return out


# ---- database reads -----------------------------------------------------------------------


def interface_hash(pf: ParsedFile) -> str:
    """What other files' resolution may read of this file: its node ids and kinds, the bindings
    of its module scope and export scope, and its class bases. A body-only edit keeps it."""
    import json

    scopes = (pf.module_id, pf.module_id + "#exports")
    data = [
        sorted((n.id, n.kind) for n in pf.nodes),
        {
            scope: sorted((name, b.kind, b.value) for name, b in pf.bindings.get(scope, {}).items())
            for scope in scopes
        },
        sorted(
            (r.source, r.form, list(r.parts), r.text) for r in pf.raw_refs if r.kind == "inherits"
        ),
    ]
    return hashlib.sha1(json.dumps(data, separators=(",", ":")).encode()).hexdigest()


def _stored_hashes_of(ctx, paths) -> dict[str, str]:
    """`_stored_hashes` for some paths only (hooks: one file, not the whole branch)."""
    paths = sorted(set(paths))
    out: dict[str, str] = {}
    for i in range(0, len(paths), 500):
        chunk = paths[i : i + 500]
        marks = ",".join("?" * len(chunk))
        for r in ctx.conn.execute(
            f"SELECT path, content_hash FROM files WHERE branch = ? AND path IN ({marks})",
            (ctx.branch, *chunk),
        ):
            out[r["path"]] = r["content_hash"]
    return out


def _stored_hashes(ctx) -> dict[str, str]:
    rows = ctx.conn.execute(
        "SELECT path, content_hash FROM files WHERE branch = ?", (ctx.branch,)
    ).fetchall()
    return {r["path"]: r["content_hash"] for r in rows}


def current_kinds(ctx) -> dict[str, tuple[str, str]]:
    """node id -> (kind, language) of every current node of the branch."""
    rows = ctx.conn.execute(
        "SELECT nv.node_id, n.kind, n.language FROM node_versions nv "
        "JOIN nodes n ON n.id = nv.node_id WHERE nv.branch = ? AND nv.valid_to IS NULL",
        (ctx.branch,),
    ).fetchall()
    return {r["node_id"]: (r["kind"], r["language"]) for r in rows}


def _current_module_ids(ctx) -> dict[str, str]:
    """path -> id of the file's current module node."""
    rows = ctx.conn.execute(
        "SELECT nv.node_id, nv.path FROM node_versions nv JOIN nodes n ON n.id = nv.node_id "
        "WHERE nv.branch = ? AND nv.valid_to IS NULL AND n.kind = 'module'",
        (ctx.branch,),
    ).fetchall()
    return {r["path"]: r["node_id"] for r in rows}


class StoredModuleIds(dict):
    """path -> current module id, read one path at a time (an index lookup), for runs that add
    and remove no file: then no module id can change, and the ids of the whole branch need not
    be computed. Behaves as the `ids` mapping of `module_id` and as `module_paths` of the
    resolvers (`get`)."""

    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        self.missing: set[str] = set()

    def _lookup(self, path: str) -> str | None:
        if dict.__contains__(self, path):
            return dict.__getitem__(self, path)
        if path in self.missing:
            return None
        row = self.ctx.conn.execute(
            "SELECT nv.node_id FROM node_versions nv JOIN nodes n ON n.id = nv.node_id "
            "WHERE nv.branch = ? AND nv.path = ? AND nv.valid_to IS NULL AND n.kind = 'module'",
            (self.ctx.branch, path),
        ).fetchone()
        if row is None:
            self.missing.add(path)
            return None
        self[path] = row[0]
        return row[0]

    def __contains__(self, path) -> bool:
        return self._lookup(path) is not None

    def __getitem__(self, path):
        found = self._lookup(path)
        if found is None:
            raise KeyError(path)
        return found

    def get(self, path, default=None):
        found = self._lookup(path)
        return default if found is None else found


def _current_versions(ctx, rel_path: str) -> dict[str, dict]:
    rows = ctx.conn.execute(
        "SELECT rowid, node_id, content_hash, path, start_line, end_line FROM node_versions "
        "WHERE branch = ? AND path = ? AND valid_to IS NULL",
        (ctx.branch, rel_path),
    ).fetchall()
    return {r["node_id"]: dict(r) for r in rows}


# ---- the algorithm ------------------------------------------------------------------------


class _Run:
    def __init__(self, ctx, kind: str, session_id: str | None):
        self.ctx = ctx
        self.conn = ctx.conn
        self.kind = kind
        self.session_id = session_id
        self.report = IndexReport()
        self.snapshot_id: int | None = None
        self._parsed_cache: dict[str, ParsedFile | None] = {}
        self._module_paths: dict[str, str] | None = None
        self.ids: dict[str, str] | None = None  # module ids, when non-Python files take part
        self._configs = None
        self.stored_ids: StoredModuleIds | None = None
        self.re_resolve: set[str] = set()  # files to resolve again without a change (config)
        self.after_commit: list = []  # run after the index is written (meta records)
        # hooks (a session) parse one file within the hook budget; other runs get more time
        self.limit_ms = HOOK_PARSE_LIMIT_MS if session_id else INDEX_PARSE_LIMIT_MS

    def configs(self):
        """The tsconfig.json files of this run, read when a TypeScript import first asks."""
        if self._configs is None:
            from esworkflow.graph.lang.typescript.tsconfig import Configs

            self._configs = Configs(
                self.ctx.root,
                tuple(self.ctx.config.scope),
                follow=self.ctx.config.path_aliases,
            )
        return self._configs

    def snapshot(self) -> int:
        if self.snapshot_id is None:
            root = self.ctx.root
            sha, info = gitutil.head_and_info(root)
            dirty = (
                1 if self.session_id else int(gitutil.is_dirty(root, list(self.ctx.config.scope)))
            )
            cur = self.conn.execute(
                "INSERT INTO snapshots(branch, commit_sha, dirty, kind, session_id, author, "
                "created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    self.ctx.branch,
                    sha,
                    dirty,
                    self.kind,
                    self.session_id,
                    info if sha else None,
                    utc_now(),
                ),
            )
            self.snapshot_id = cur.lastrowid
        return self.snapshot_id

    def parse_disk(self, rel_path: str) -> ParsedFile | None:
        """A file that is resolved again without a change of its own. A non-Python file comes
        from the pass 1 cache when its hash and module id still match."""
        if rel_path not in self._parsed_cache:
            try:
                data = (self.ctx.root / rel_path).read_bytes()
            except OSError:
                self._parsed_cache[rel_path] = None
                return None
            pf = None
            digest = ""
            if not _is_python(rel_path):
                digest = file_hash(data)
                mid = module_id(self.ctx, rel_path, self.ids)
                pf = pass1_cache.load(self.conn, self.ctx.branch, rel_path, digest, mid)
            if pf is None:
                pf = parse_text(self.ctx, data, rel_path, self.ids, limit_ms=self.limit_ms)
                if digest and pf.error is None:
                    pass1_cache.store(self.conn, self.ctx.branch, pf, digest)
            self._parsed_cache[rel_path] = pf
        return self._parsed_cache[rel_path]

    def lookup_module(self, mod_id: str) -> ParsedFile | None:
        if self._module_paths is None:
            self._module_paths = {}
        if mod_id not in self._module_paths:  # one index lookup per module asked for
            row = self.conn.execute(
                "SELECT nv.path FROM node_versions nv JOIN nodes n ON n.id = nv.node_id "
                "WHERE nv.branch = ? AND nv.node_id = ? AND nv.valid_to IS NULL "
                "AND n.kind = 'module'",
                (self.ctx.branch, mod_id),
            ).fetchone()
            self._module_paths[mod_id] = row[0] if row else None
        path = self._module_paths.get(mod_id)
        if path is None:
            return None
        pf = self.parse_disk(path)
        return pf if pf is not None and pf.error is None else None

    def _plan_ids(self, stored: dict[str, str], candidates: list[str], deleted: list[str]):
        """Module ids for this run, and the stored files whose id changes (a file of another
        language now claims it, or gave it up): they are parsed again under the new id."""
        if all(_is_python(p) for p in candidates) and not self._has_other_languages():
            return set()  # Python ids depend on the path alone
        if all(p in stored for p in candidates) and not any(p in stored for p in deleted):
            # No file comes or goes: every module id stays as stored (an edit, a hook).
            self.ids = self.stored_ids = StoredModuleIds(self.ctx)
            return set()
        self.ids = module_ids(self.ctx, candidates, deleted)
        current = _current_module_ids(self.ctx)
        return {
            p
            for p, mid in self.ids.items()
            if not _is_python(p)
            and p in current
            and current[p] != mid
            and in_scope(self.ctx, p)  # disabled or without parser: it leaves at the next walk
        }

    def _has_other_languages(self) -> bool:
        """Whether the branch holds a file that is not Python (its module id may collide)."""
        return (
            self.conn.execute(
                "SELECT 1 FROM files WHERE branch = ? AND language != 'python' LIMIT 1",
                (self.ctx.branch,),
            ).fetchone()
            is not None
        )

    def _stored_interfaces(self, paths: list[str]) -> dict[str, str]:
        out: dict[str, str] = {}
        for i in range(0, len(paths), 500):
            chunk = paths[i : i + 500]
            marks = ",".join("?" * len(chunk))
            for r in self.conn.execute(
                f"SELECT path, interface_hash FROM files WHERE branch = ? AND path IN ({marks}) "
                "AND interface_hash IS NOT NULL",
                (self.ctx.branch, *chunk),
            ):
                out[r["path"]] = r["interface_hash"]
        return out

    def _retry_later(self, pf: ParsedFile) -> bool:
        """A parse that stopped at the hook's short time limit, or found no parser, says
        nothing about the file: keep no hash, so a later run with more time parses it."""
        error = pf.error or ""
        if error.startswith(PARSER_UNAVAILABLE):
            return True
        return error.startswith("ParseTimeout:") and self.limit_ms < INDEX_PARSE_LIMIT_MS

    def run(self, candidates: list[str], deleted: list[str]) -> IndexReport:
        start = time.perf_counter()
        ctx, report = self.ctx, self.report
        if self.session_id:  # a hook: only the hashes of the files it was given
            stored = _stored_hashes_of(ctx, [*candidates, *deleted])
        else:
            stored = _stored_hashes(ctx)
        report.files_seen = len(candidates)
        renamed = self._plan_ids(stored, candidates, deleted)
        candidates = list(dict.fromkeys([*candidates, *sorted(renamed)]))

        to_parse: list[tuple[str, str]] = []
        for rel_path in candidates:
            try:
                data = (ctx.root / rel_path).read_bytes()
            except OSError:
                deleted.append(rel_path)
                continue
            digest = file_hash(data)
            if stored.get(rel_path) == digest and rel_path not in renamed:
                report.cache_hits += 1
                continue
            to_parse.append((rel_path, digest))
            self._parsed_cache[rel_path] = parse_text(
                ctx, data, rel_path, self.ids, limit_ms=self.limit_ms
            )
        deleted = sorted({p for p in deleted if p in stored})

        self.re_resolve &= set(stored)
        if to_parse or deleted or self.re_resolve:
            with db.transaction(self.conn):
                self._apply(to_parse, deleted)
        for action in self.after_commit:
            with db.transaction(self.conn):
                action()
        report.snapshot_id = self.snapshot_id
        if report.added or report.modified or report.deleted:
            from esworkflow.vault.stale import detect_stale

            detect_stale(ctx, [*report.added, *report.modified, *report.deleted])
        if not self.session_id:  # hooks never print the totals: two scans of every edge
            report.edges_total = self.conn.execute(
                "SELECT count(*) FROM edges WHERE branch = ? AND valid_to IS NULL", (ctx.branch,)
            ).fetchone()[0]
            report.unresolved_edges = self.conn.execute(
                "SELECT count(*) FROM edges WHERE branch = ? AND valid_to IS NULL "
                "AND target LIKE 'unresolved:%'",
                (ctx.branch,),
            ).fetchone()[0]
        report.duration_ms = (time.perf_counter() - start) * 1000
        return report

    def _apply(self, to_parse: list[tuple[str, str]], deleted: list[str]) -> None:
        ctx, conn, report = self.ctx, self.conn, self.report
        now = utc_now()
        parsed: list[ParsedFile] = []
        old_interfaces = self._stored_interfaces([p for p, _ in to_parse])
        same_interface: set[str] = set()  # files whose edit changes nothing other files read
        for rel_path, digest in to_parse:
            pf = self._parsed_cache[rel_path]
            report.files_parsed += 1
            if self._retry_later(pf):
                digest = ""  # matches no file: the next run parses it again
            conn.execute(
                "INSERT INTO files(path, branch, content_hash, error, indexed_at, language) "
                "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(path, branch) DO UPDATE SET "
                "content_hash = excluded.content_hash, error = excluded.error, "
                "indexed_at = excluded.indexed_at, language = excluded.language",
                (rel_path, ctx.branch, digest, pf.error, now, pf.language),
            )
            if pf.error:
                report.syntax_errors += 1
                report.errors[rel_path] = pf.error
                continue  # keep the previous versions of its nodes
            if pf.language != "python" and digest:
                pass1_cache.store(conn, ctx.branch, pf, digest)
            report.collisions += pf.collisions
            parsed.append(pf)
            interface = interface_hash(pf)
            if old_interfaces.get(rel_path) == interface:
                same_interface.add(rel_path)
            conn.execute(
                "UPDATE files SET interface_hash = ? WHERE path = ? AND branch = ?",
                (interface, rel_path, ctx.branch),
            )

        # Known ids after pass 1: current ids of the branch, with the re-parsed files replaced.
        gone: set[str] = set()
        for rel_path in {pf.path for pf in parsed} | set(deleted):
            gone.update(_current_versions(ctx, rel_path))
        kinds = LazyKinds(ctx, gone)
        for pf in parsed:
            for node in pf.nodes:
                kinds[node.id] = (node.kind, pf.language)

        # Node versions.
        changed_ids: set[str] = set()
        added_ids: set[str] = set()
        for pf in parsed:
            file_changed: set[str] = set()
            self._update_versions(pf, file_changed, added_ids, pf.language)
            if pf.path not in same_interface:
                changed_ids |= file_changed
        for rel_path in deleted:
            for node_id, row in _current_versions(ctx, rel_path).items():
                self._close_version(row["rowid"])
                report.deleted.append(node_id)
                changed_ids.add(node_id)
            conn.execute("DELETE FROM files WHERE path = ? AND branch = ?", (rel_path, ctx.branch))
            pass1_cache.forget(conn, ctx.branch, rel_path)
            report.files_deleted += 1

        # Which files must be resolved again.
        resolve_paths = {pf.path for pf in parsed}
        resolve_paths |= self._dependent_paths(changed_ids, added_ids)
        resolve_paths |= self.re_resolve
        resolve_paths -= set(deleted)
        to_resolve = [pf for pf in parsed]
        for rel_path in sorted(resolve_paths - {pf.path for pf in parsed}):
            pf = self.parse_disk(rel_path)
            if pf is not None and pf.error is None:
                to_resolve.append(pf)

        resolution = resolve_full(
            to_resolve,
            kinds,
            lookup_module=self.lookup_module,
            module_paths=self.stored_ids or StoredModuleIds(ctx),
            aliases=lambda from_path, spec: self.configs().aliases(from_path, spec),
        )
        for node_id, kind in resolution.external.items():
            conn.execute(
                "INSERT INTO nodes(id, kind, external, language) VALUES (?, ?, 1, ?) "
                "ON CONFLICT(id) DO UPDATE SET kind = excluded.kind, "
                "language = excluded.language WHERE nodes.external = 1",
                (node_id, kind, resolution.external_language.get(node_id, "python")),
            )
        for node_id in resolution.unresolved:
            conn.execute(
                "INSERT OR IGNORE INTO nodes(id, kind, external, language) "
                "VALUES (?, 'unresolved', 0, '')",
                (node_id,),
            )
        self._update_edges({pf.path for pf in to_resolve} | set(deleted), resolution.edges)

        report.nodes_added = len(report.added)
        report.nodes_modified = len(report.modified)
        report.nodes_deleted = len(report.deleted)

    def _close_version(self, rowid: int) -> None:
        self.conn.execute(
            "UPDATE node_versions SET valid_to = ? WHERE rowid = ?", (self.snapshot(), rowid)
        )

    def _insert_version(self, node: Node, language: str = "python") -> None:
        conn, branch = self.conn, self.ctx.branch
        conn.execute(
            "INSERT INTO nodes(id, kind, external, language, source_kind) VALUES (?, ?, 0, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET kind = excluded.kind, external = 0, "
            "language = excluded.language, source_kind = excluded.source_kind",
            (node.id, node.kind, language, node.source_kind),
        )
        # The same id defined in another file (two files with one module id): last one wins.
        for row in conn.execute(
            "SELECT rowid FROM node_versions WHERE branch = ? AND node_id = ? "
            "AND valid_to IS NULL AND path != ?",
            (branch, node.id, node.path),
        ).fetchall():
            self._close_version(row["rowid"])
            self.report.collisions += 1
        conn.execute(
            "INSERT INTO node_versions(node_id, branch, content_hash, text, doc, path, "
            "start_line, end_line, valid_from) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                node.id,
                branch,
                node.content_hash,
                node.text,
                node.doc,
                node.path,
                node.start_line,
                node.end_line,
                self.snapshot(),
            ),
        )

    def _update_versions(
        self, pf: ParsedFile, changed: set[str], added: set[str], language: str = "python"
    ) -> None:
        current = _current_versions(self.ctx, pf.path)
        report = self.report
        for node in pf.nodes:
            old = current.pop(node.id, None)
            if old is None:
                self._insert_version(node, language)
                report.added.append(node.id)
                changed.add(node.id)
                added.add(node.id)
            elif old["content_hash"] == node.content_hash:
                if (old["start_line"], old["end_line"]) != (node.start_line, node.end_line):
                    self.conn.execute(
                        "UPDATE node_versions SET path = ?, start_line = ?, end_line = ? "
                        "WHERE rowid = ?",
                        (node.path, node.start_line, node.end_line, old["rowid"]),
                    )
            else:
                self._close_version(old["rowid"])
                self._insert_version(node, language)
                report.modified.append(node.id)
                changed.add(node.id)
        for node_id, row in current.items():
            self._close_version(row["rowid"])
            report.deleted.append(node_id)
            changed.add(node_id)

    def _dependent_paths(self, changed: set[str], added: set[str]) -> set[str]:
        """Files with an edge to or from a changed node, or to an unresolved id that an added
        node may now resolve."""
        if not changed:
            return set()
        conn, branch = self.conn, self.ctx.branch
        paths: set[str] = set()
        ids = sorted(changed)
        for i in range(0, len(ids), 500):
            chunk = ids[i : i + 500]
            marks = ",".join("?" * len(chunk))
            rows = conn.execute(
                f"SELECT DISTINCT path FROM edges WHERE branch = ? AND valid_to IS NULL "
                f"AND (target IN ({marks}) OR source IN ({marks}))",
                (branch, *chunk, *chunk),
            ).fetchall()
            paths.update(r["path"] for r in rows if r["path"])
        if added:
            names = {node_id.rsplit(".", 1)[-1] for node_id in added}
            rows = conn.execute(
                "SELECT DISTINCT path, target FROM edges WHERE branch = ? AND valid_to IS NULL "
                "AND target LIKE 'unresolved:%'",
                (branch,),
            ).fetchall()
            for r in rows:
                text = r["target"][len(UNRESOLVED_PREFIX) :]
                if r["path"] and any(name in text for name in names):
                    paths.add(r["path"])
        return paths

    def _update_edges(self, paths: set[str], new_edges: list[Edge]) -> None:
        conn, branch = self.conn, self.ctx.branch
        old: dict[tuple, dict] = {}
        for rel_path in paths:
            for r in conn.execute(
                "SELECT rowid, source, target, type, key, path, line FROM edges "
                "WHERE branch = ? AND path = ? AND valid_to IS NULL",
                (branch, rel_path),
            ).fetchall():
                old[(r["source"], r["target"], r["type"], r["key"])] = dict(r)
        inserted_ends: set[str] = set()
        for edge in new_edges:
            ident = (edge.source, edge.target, edge.type, edge.key)
            row = old.pop(ident, None)
            if row is None:
                inserted_ends.update((edge.source, edge.target))
                conn.execute(
                    "INSERT INTO edges(branch, source, target, type, key, path, line, "
                    "valid_from) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        branch,
                        edge.source,
                        edge.target,
                        edge.type,
                        edge.key,
                        edge.path,
                        edge.line,
                        self.snapshot(),
                    ),
                )
            elif (row["path"], row["line"]) != (edge.path, edge.line):
                conn.execute(
                    "UPDATE edges SET path = ?, line = ? WHERE rowid = ?",
                    (edge.path, edge.line, row["rowid"]),
                )
        touched_ends: set[str] = set()
        for row in old.values():
            conn.execute(
                "UPDATE edges SET valid_to = ? WHERE rowid = ?", (self.snapshot(), row["rowid"])
            )
            touched_ends.update((row["source"], row["target"]))
        touched_ends.update(inserted_ends)
        # Cards show callers, callees and tests: an edge change makes both ends' cards stale.
        ends = sorted(touched_ends)
        for i in range(0, len(ends), 500):
            chunk = ends[i : i + 500]
            marks = ",".join("?" * len(chunk))
            conn.execute(f"DELETE FROM card_cache WHERE node_id IN ({marks})", chunk)


def _has_index(conn, branch: str) -> bool:
    return (
        conn.execute("SELECT 1 FROM files WHERE branch = ? LIMIT 1", (branch,)).fetchone()
        is not None
        or conn.execute(
            "SELECT 1 FROM node_versions WHERE branch = ? AND valid_to IS NULL LIMIT 1", (branch,)
        ).fetchone()
        is not None
    )


def seed_branch(ctx) -> str | None:
    """Give a branch the brain has never indexed (a new linked worktree, a new branch) a copy of
    the current graph of an indexed branch: the main worktree's branch, else the branch with the
    most files. Without it, the first edit would count every node of the file as added and the
    pre-edit gate would see no nodes. Files that differ between the branches are found by the
    hash comparison of the next sync. Returns the source branch when it seeded."""
    conn = ctx.conn
    if _has_index(conn, ctx.branch):
        return None
    source = None
    try:
        main = gitutil.current_branch(Path(ctx.brain).parent)
        if main != ctx.branch and _has_index(conn, main):
            source = main
    except gitutil.GitError:
        pass
    if source is None:
        row = conn.execute(
            "SELECT branch FROM files WHERE branch != ? GROUP BY branch "
            "ORDER BY count(*) DESC, branch LIMIT 1",
            (ctx.branch,),
        ).fetchone()
        source = row[0] if row else None
    if source is None:
        return None
    with db.transaction(conn):
        if _has_index(conn, ctx.branch):  # another process seeded it meanwhile
            return None
        snap = conn.execute(
            "INSERT INTO snapshots(branch, commit_sha, dirty, kind, session_id, author, "
            "created_at) VALUES (?, ?, 0, 'seed', NULL, ?, ?)",
            (ctx.branch, gitutil.head_sha(ctx.root), f"seeded from {source}", utc_now()),
        ).lastrowid
        conn.execute(
            "INSERT INTO files(path, branch, content_hash, error, indexed_at, language) "
            "SELECT path, ?, content_hash, error, indexed_at, language FROM files "
            "WHERE branch = ?",
            (ctx.branch, source),
        )
        conn.execute(
            "INSERT INTO node_versions(node_id, branch, content_hash, text, doc, path, "
            "start_line, end_line, valid_from, valid_to) SELECT node_id, ?, content_hash, text, "
            "doc, path, start_line, end_line, ?, NULL FROM node_versions "
            "WHERE branch = ? AND valid_to IS NULL",
            (ctx.branch, snap, source),
        )
        conn.execute(
            "INSERT INTO edges(branch, source, target, type, key, path, line, valid_from, "
            "valid_to) SELECT ?, source, target, type, key, path, line, ?, NULL FROM edges "
            "WHERE branch = ? AND valid_to IS NULL",
            (ctx.branch, snap, source),
        )
        conn.execute(
            "INSERT OR IGNORE INTO chunks(kind, ref_id, part, node_id, path, branch, "
            "content_hash, text, token_count) SELECT kind, ref_id, part, node_id, path, ?, "
            "content_hash, text, token_count FROM chunks WHERE kind = 'code' AND branch = ?",
            (ctx.branch, source),
        )
    return source


SKIPPED_KEY = "skipped_files:"  # meta key prefix, per branch: {language: files}


def _record_skipped(ctx, report: IndexReport, found: Scan) -> None:
    import json

    report.skipped = found.skipped
    with db.transaction(ctx.conn):
        ctx.conn.execute(
            "INSERT INTO meta(key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (SKIPPED_KEY + ctx.branch, json.dumps(report.skipped, sort_keys=True)),
        )


def skipped_files(ctx) -> dict[str, int]:
    """Files the last full walk of this branch left out because their parser is missing."""
    import json

    row = ctx.conn.execute(
        "SELECT value FROM meta WHERE key = ?", (SKIPPED_KEY + ctx.branch,)
    ).fetchone()
    try:
        data = json.loads(row[0]) if row else {}
    except ValueError:
        return {}
    return {str(k): int(v) for k, v in data.items()} if isinstance(data, dict) else {}


def language_stats(ctx) -> dict[str, dict]:
    """Per language of the branch: files, current nodes, edges (by the language of their source)
    and the call targets that are internal, external and unresolved."""
    conn, branch = ctx.conn, ctx.branch
    stats: dict[str, dict] = {}

    def entry(language: str) -> dict:
        return stats.setdefault(
            language or "?",
            {"files": 0, "nodes": 0, "edges": 0, "internal": 0, "external": 0, "unresolved": 0},
        )

    for r in conn.execute(
        "SELECT language, count(*) AS n FROM files WHERE branch = ? GROUP BY language", (branch,)
    ):
        entry(r["language"])["files"] = r["n"]
    for r in conn.execute(
        "SELECT n.language, count(*) AS n FROM node_versions nv JOIN nodes n ON n.id = nv.node_id "
        "WHERE nv.branch = ? AND nv.valid_to IS NULL GROUP BY n.language",
        (branch,),
    ):
        entry(r["language"])["nodes"] = r["n"]
    for r in conn.execute(
        "SELECT ns.language, e.type, CASE WHEN nt.kind = 'unresolved' THEN 'unresolved' "
        "WHEN nt.external = 1 THEN 'external' ELSE 'internal' END AS target, count(*) AS n "
        "FROM edges e JOIN nodes ns ON ns.id = e.source JOIN nodes nt ON nt.id = e.target "
        "WHERE e.branch = ? AND e.valid_to IS NULL GROUP BY 1, 2, 3",
        (branch,),
    ):
        item = entry(r["language"])
        item["edges"] += r["n"]
        if r["type"] == "calls":
            item[r["target"]] += r["n"]
    return {k: v for k, v in stats.items() if k != "?"}


CONFIGS_KEY = "ts_configs:"  # meta key prefix, per branch: path aliases state of the last walk


def _config_state(ctx, found: Scan) -> dict[str, str]:
    """Hash of every tsconfig.json and jsconfig.json under the scope, and the option."""
    state = {"path_aliases": str(ctx.config.path_aliases)}
    for rel in found.configs:
        try:
            state[rel] = file_hash((ctx.root / rel).read_bytes())
        except OSError:
            continue
    return state


def _check_configs(ctx, run: _Run, found: Scan) -> None:
    """Full walks only (never hooks): files governed by a config that changed since the last
    walk are resolved again; a config with `extends` or an error is reported once."""
    import json

    from esworkflow.graph.lang.typescript import FAMILY

    if not any(lang.family == FAMILY and lang.available() for lang in _enabled(ctx)):
        return  # without the extra, config files are never read (I2)
    from esworkflow.graph.lang.typescript.tsconfig import read_config

    state = _config_state(ctx, found)
    row = ctx.conn.execute(
        "SELECT value FROM meta WHERE key = ?", (CONFIGS_KEY + ctx.branch,)
    ).fetchone()
    try:
        old = json.loads(row[0]) if row else None
    except ValueError:
        old = {}
    for rel in found.configs:
        config = read_config(ctx.root, rel)
        if config.error:
            run.report.notes.append(f"{rel}: not read ({config.error}); its aliases are not used")
        elif config.extends:
            run.report.notes.append(
                f"{rel}: `extends` is not followed; only its own baseUrl and paths are used"
            )
    if old is not None and old != state:
        family_files = [
            p for p in _stored_hashes(ctx) if (lang := language_for(p)) and lang.family == FAMILY
        ]
        if old.get("path_aliases") != state["path_aliases"]:
            run.re_resolve |= set(family_files)
        else:
            changed = {k for k in set(old) | set(state) if old.get(k) != state.get(k)}
            folders = {posixpath.dirname(k) for k in changed}
            run.re_resolve |= {
                p for p in family_files if any(not f or p.startswith(f + "/") for f in folders)
            }
    run.after_commit.append(
        lambda: ctx.conn.execute(
            "INSERT INTO meta(key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (CONFIGS_KEY + ctx.branch, json.dumps(state, sort_keys=True)),
        )
    )


_REQUIRES = re.compile(r"(>=|~=|==|>)\s*(\d+)\.(\d+)")


def required_python(ctx) -> tuple[tuple[int, int], str, str] | None:
    """The lowest Python the project asks for: `project.requires-python` of the first
    pyproject.toml at a scope root or the repository root, read as data. Returns
    ((major, minor), the specifier, the file's repository path)."""
    import tomllib

    roots = [s.strip("/") for s in ctx.config.scope if s not in (".", "")] + [""]
    for root in dict.fromkeys(roots):
        rel = f"{root}/pyproject.toml" if root else "pyproject.toml"
        try:
            data = tomllib.loads((ctx.root / rel).read_text(encoding="utf-8"))
        except (OSError, ValueError, UnicodeDecodeError):
            continue
        project = data.get("project")
        spec = project.get("requires-python") if isinstance(project, dict) else None
        if not isinstance(spec, str):
            continue
        lows = [(int(m[1]), int(m[2])) for m in _REQUIRES.findall(spec)]
        if lows:
            return max(lows), spec, rel
    return None


def _check_python_version(ctx, report: IndexReport) -> None:
    """`ast` reads the syntax of the Python that runs EsWorkflow. When Python files do not
    parse and the project asks for a newer Python, say so: the fix is a newer interpreter."""
    failed = ctx.conn.execute(
        "SELECT count(*) FROM files WHERE branch = ? AND language = 'python' AND error IS NOT NULL",
        (ctx.branch,),
    ).fetchone()[0]
    if not failed:
        return
    required = required_python(ctx)
    running = sys.version_info[:2]
    if required is None or required[0] <= running:
        return
    (major, minor), spec, rel = required
    report.notes.append(
        f"{failed} Python file(s) did not parse with Python {running[0]}.{running[1]}, which "
        f"runs EsWorkflow; the project asks for Python {spec} ({rel}). Install EsWorkflow "
        f"with Python {major}.{minor} or newer (uv tool install --force --python "
        f"{major}.{minor} ...) and run es index again"
    )


def full_index(ctx, *, session_id: str | None = None) -> IndexReport:
    seed_branch(ctx)
    found = scan(ctx)
    files = found.files
    present = set(files)
    gone = [p for p in _stored_hashes(ctx) if p not in present]
    run = _Run(ctx, "full", session_id)
    _check_configs(ctx, run, found)
    report = run.run(files, gone)
    _record_skipped(ctx, report, found)
    _check_python_version(ctx, report)
    if report.files_parsed:
        ctx.conn.execute("ANALYZE")  # statistics for the query planner (tens of ms)
    return report


def index_files(ctx, rel_paths: list[str], *, session_id: str | None = None) -> IndexReport:
    """Incremental index of the given repo-relative paths. Paths outside the scope are ignored;
    paths that no longer exist on disk are treated as deleted."""
    seed_branch(ctx)
    candidates, deleted = [], []
    for rel_path in dict.fromkeys(rel_paths):
        if not in_scope(ctx, rel_path):
            # Out of scope now (excluded, language disabled, parser missing): if it was
            # indexed before, its nodes leave the graph. `run` ignores paths never stored.
            if language_for(rel_path) is not None:
                deleted.append(rel_path)
            continue
        if (ctx.root / rel_path).is_file():
            candidates.append(rel_path)
        else:
            deleted.append(rel_path)
    return _Run(ctx, "incremental", session_id).run(candidates, deleted)


def sync_with_git(ctx) -> IndexReport:
    """Catch up when hooks did not run: hash every file under the scope (no parsing) and index
    the ones that differ from the stored hashes."""
    seed_branch(ctx)
    stored = _stored_hashes(ctx)
    found = scan(ctx)
    files = found.files
    differing = []
    for rel_path in files:
        try:
            digest = file_hash((ctx.root / rel_path).read_bytes())
        except OSError:
            continue
        if stored.get(rel_path) != digest:
            differing.append(rel_path)
    present = set(files)
    gone = [p for p in stored if p not in present]
    run = _Run(ctx, "incremental", None)
    _check_configs(ctx, run, found)
    report = run.run(differing, gone)
    report.files_seen = len(files)
    report.cache_hits = len(files) - len(differing)
    _record_skipped(ctx, report, found)
    _check_python_version(ctx, report)
    return report
