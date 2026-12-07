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
        "SELECT nv.node_id, n.kind, nv.path, nv.start_line, nv.end_line, nv.text "
        "FROM node_versions nv JOIN nodes n ON n.id = nv.node_id "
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
                f"SELECT id, kind, external FROM nodes WHERE id IN ({marks})", chunk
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
                }
    return list(nodes.values()), edges


def _write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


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
    _write_json(Path(out_path), data)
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
