"""Export the current graph of a branch in node-link JSON form."""

from __future__ import annotations

import json
import os
from collections import Counter
from pathlib import Path

from esworkflow import gitutil
from esworkflow.timeutil import utc_now


def current_graph(ctx) -> tuple[list[dict], list[dict]]:
    """Nodes and edges of the branch. Nodes are the internal nodes with a current version plus
    every external or unresolved node that a current edge points to."""
    conn, branch = ctx.conn, ctx.branch
    nodes: dict[str, dict] = {}
    for r in conn.execute(
        "SELECT nv.node_id, n.kind, nv.path, nv.start_line, nv.end_line, nv.text, n.language, "
        "n.source_kind FROM node_versions nv JOIN nodes n ON n.id = nv.node_id "
        "WHERE nv.branch = ? AND nv.valid_to IS NULL ORDER BY nv.path, nv.start_line, nv.node_id",
        (branch,),
    ):
        nodes[r["node_id"]] = {
            "id": r["node_id"],
            "name": r["node_id"],
            "kind": r["kind"],
            "path": r["path"],
            "start_line": r["start_line"],
            "end_line": r["end_line"],
            "external": False,
            "text": r["text"],
            "language": r["language"],
            "source_kind": r["source_kind"],
        }
    edges = []
    for r in conn.execute(
        "SELECT source, target, type, key, path, line FROM edges "
        "WHERE branch = ? AND valid_to IS NULL ORDER BY path, line, source, target, type, key",
        (branch,),
    ):
        edges.append(dict(r))
    missing = {e["target"] for e in edges} - nodes.keys()
    missing |= {e["source"] for e in edges} - nodes.keys()
    if missing:
        ids = sorted(missing)
        for i in range(0, len(ids), 500):
            chunk = ids[i : i + 500]
            marks = ",".join("?" * len(chunk))
            for r in conn.execute(
                f"SELECT id, kind, external, language, source_kind FROM nodes "
                f"WHERE id IN ({marks})",
                chunk,
            ):
                nodes[r["id"]] = {
                    "id": r["id"],
                    "name": r["id"],
                    "kind": r["kind"],
                    "path": None,
                    "start_line": None,
                    "end_line": None,
                    "external": bool(r["external"]),
                    "text": "",
                    "language": r["language"] or None,
                    "source_kind": r["source_kind"],
                }
    return list(nodes.values()), edges


def snapshot_text(ctx) -> str:
    """The current graph of the branch as sorted text lines, for golden snapshot tests.

    One line per internal node, `node <id> <kind> <path>:<start>-<end>`, followed by the
    node's `source_kind` when it has one (`function`, `arrow`, `interface`, ...; Python nodes have
    none), and one per edge, `edge <type> <source> -> <target>`. External and unresolved nodes
    appear as edge ends only. The format is fixed: later fields are only ever added at the end.
    """
    conn, branch = ctx.conn, ctx.branch
    lines = [
        f"node {r['node_id']} {r['kind']} {r['path']}:{r['start_line']}-{r['end_line']}"
        + (f" {r['source_kind']}" if r["source_kind"] else "")
        for r in conn.execute(
            "SELECT nv.node_id, n.kind, nv.path, nv.start_line, nv.end_line, n.source_kind "
            "FROM node_versions nv JOIN nodes n ON n.id = nv.node_id "
            "WHERE nv.branch = ? AND nv.valid_to IS NULL",
            (branch,),
        )
    ]
    lines += [
        f"edge {r['type']} {r['source']} -> {r['target']}"
        for r in conn.execute(
            "SELECT source, target, type FROM edges WHERE branch = ? AND valid_to IS NULL",
            (branch,),
        )
    ]
    return "".join(line + "\n" for line in sorted(lines))


def _write_json(path: Path, data, *, indent: int | None = 1) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=indent, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def read_stats(out_path: Path) -> dict | None:
    try:
        data = json.loads(Path(out_path).with_name("stats.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def graph_is_current(ctx, out_path: Path) -> dict | None:
    """The stored stats when graph.json was written for this branch and commit (callers only
    ask after an index that changed nothing)."""
    stats = read_stats(out_path)
    if (
        stats is None
        or not Path(out_path).is_file()
        or stats.get("branch") != ctx.branch
        or stats.get("base_commit") != gitutil.head_sha(ctx.root)
    ):
        return None
    return stats


def export_graph(ctx, out_path: Path) -> dict:
    """Write graph.json to `out_path` and stats.json next to it. Returns the stats."""
    nodes, edges = current_graph(ctx)
    base_commit = gitutil.head_sha(ctx.root)
    data = {
        "directed": True,
        "multigraph": True,
        "graph": {
            "repo": ctx.main_root.name,
            "scope": list(ctx.config.scope),
            "base_commit": base_commit,
            "id_scheme": "python-fqn-v1",
        },
        "nodes": nodes,
        "edges": edges,
    }
    _write_json(Path(out_path), data, indent=None)  # the C encoder: no indent
    stats = {
        "branch": ctx.branch,
        "base_commit": base_commit,
        "created_at": utc_now(),
        "nodes": len(nodes),
        "edges": len(edges),
        "nodes_by_kind": dict(Counter(n["kind"] for n in nodes)),
        "external_nodes": sum(1 for n in nodes if n["external"]),
        "edges_by_type": dict(Counter(e["type"] for e in edges)),
        "unresolved_edges": sum(1 for e in edges if e["target"].startswith("unresolved:")),
    }
    _write_json(Path(out_path).with_name("stats.json"), stats)
    return stats


def graph_counts(ctx) -> dict:
    """Node and edge counts of the current graph, with the same node set as `current_graph`."""
    conn, branch = ctx.conn, ctx.branch
    by_kind: Counter = Counter()
    for r in conn.execute(
        "SELECT n.kind, count(*) AS c FROM node_versions nv JOIN nodes n ON n.id = nv.node_id "
        "WHERE nv.branch = ? AND nv.valid_to IS NULL GROUP BY n.kind",
        (branch,),
    ):
        by_kind[r["kind"]] += r["c"]
    external = 0
    for r in conn.execute(
        "SELECT n.kind, n.external, count(*) AS c FROM nodes n WHERE n.id IN ("
        "  SELECT target FROM edges WHERE branch = ? AND valid_to IS NULL"
        "  UNION SELECT source FROM edges WHERE branch = ? AND valid_to IS NULL"
        ") AND n.id NOT IN ("
        "  SELECT node_id FROM node_versions WHERE branch = ? AND valid_to IS NULL"
        ") GROUP BY n.kind, n.external",
        (branch, branch, branch),
    ):
        key = r["kind"] if r["kind"] == "unresolved" else f"external {r['kind']}"
        by_kind[key] += r["c"]
        external += r["c"] if r["external"] else 0
    edges_by_type = Counter()
    for r in conn.execute(
        "SELECT type, count(*) AS c FROM edges WHERE branch = ? AND valid_to IS NULL GROUP BY type",
        (branch,),
    ):
        edges_by_type[r["type"]] = r["c"]
    unresolved_edges = conn.execute(
        "SELECT count(*) FROM edges WHERE branch = ? AND valid_to IS NULL "
        "AND target LIKE 'unresolved:%'",
        (branch,),
    ).fetchone()[0]
    unresolved_calls = conn.execute(
        "SELECT count(*) FROM edges WHERE branch = ? AND valid_to IS NULL AND type = 'calls' "
        "AND target LIKE 'unresolved:%'",
        (branch,),
    ).fetchone()[0]
    return {
        "nodes": sum(by_kind.values()),
        "nodes_by_kind": dict(by_kind),
        "external_nodes": external,
        "edges": sum(edges_by_type.values()),
        "edges_by_type": dict(edges_by_type),
        "unresolved_edges": unresolved_edges,
        "unresolved_calls": unresolved_calls,
    }
