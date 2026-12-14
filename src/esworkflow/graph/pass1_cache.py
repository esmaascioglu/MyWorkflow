"""Pass 1 results of non-Python files, stored so that resolving a file again needs no parser.

Standard library only (hook path). Python files are not stored: `ast` parses them faster than the
cache could be read. Node text and docs are left out: resolution reads ids, kinds, parents and
lines only, and a cached result is used for resolution only, never for node versions.
"""

from __future__ import annotations

import json

from esworkflow.graph.model import Binding, Node, ParsedFile, RawRef

# Changes whenever an extractor changes what it returns, so older rows are parsed again.
PASS1_FORMAT = "1"


def key(digest: str) -> str:
    return f"{PASS1_FORMAT}:{digest}"


def dumps(pf: ParsedFile) -> str:
    return json.dumps(
        {
            "nodes": [
                [n.id, n.kind, n.start_line, n.end_line, n.content_hash, n.parent, n.source_kind]
                for n in pf.nodes
            ],
            "refs": [
                [r.kind, r.source, r.form, list(r.parts), r.text, list(r.scopes), r.line, r.cls_id]
                for r in pf.raw_refs
            ],
            "bindings": {
                scope: {name: [b.kind, b.value] for name, b in table.items()}
                for scope, table in pf.bindings.items()
            },
            "collisions": pf.collisions,
            "language": pf.language,
        },
        separators=(",", ":"),
    )


def loads(path: str, module_id: str, data: str) -> ParsedFile:
    raw = json.loads(data)
    nodes = [
        Node(i, kind, path, start, end, "", None, digest, parent, source_kind)
        for i, kind, start, end, digest, parent, source_kind in raw["nodes"]
    ]
    refs = [
        RawRef(kind, source, form, tuple(parts), text, tuple(scopes), line, cls_id)
        for kind, source, form, parts, text, scopes, line, cls_id in raw["refs"]
    ]
    bindings = {
        scope: {name: Binding(kind, value) for name, (kind, value) in table.items()}
        for scope, table in raw["bindings"].items()
    }
    return ParsedFile(
        path,
        module_id,
        nodes,
        refs,
        None,
        bindings=bindings,
        collisions=raw["collisions"],
        language=raw["language"],
    )


def store(conn, branch: str, pf: ParsedFile, digest: str) -> None:
    conn.execute(
        "INSERT INTO pass1_cache(path, branch, cache_key, module_id, data) VALUES (?, ?, ?, ?, ?) "
        "ON CONFLICT(path, branch) DO UPDATE SET cache_key = excluded.cache_key, "
        "module_id = excluded.module_id, data = excluded.data",
        (pf.path, branch, key(digest), pf.module_id, dumps(pf)),
    )


def load(conn, branch: str, path: str, digest: str, module_id: str) -> ParsedFile | None:
    row = conn.execute(
        "SELECT cache_key, module_id, data FROM pass1_cache WHERE path = ? AND branch = ?",
        (path, branch),
    ).fetchone()
    if row is None or row[0] != key(digest) or row[1] != module_id:
        return None
    try:
        return loads(path, module_id, row[2])
    except (ValueError, TypeError, KeyError):
        return None


def forget(conn, branch: str, path: str | None = None) -> None:
    if path is None:
        conn.execute("DELETE FROM pass1_cache WHERE branch = ?", (branch,))
    else:
        conn.execute("DELETE FROM pass1_cache WHERE path = ? AND branch = ?", (path, branch))
