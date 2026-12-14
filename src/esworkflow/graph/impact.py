"""Blast radius of a change: the changed nodes, their callers up to `hops` away, and their
direct callees."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field

from esworkflow import gitutil
from esworkflow.graph import query
from esworkflow.graph.index import in_scope, parse_text

_WALK_TYPES = ("calls", "imports", "inherits")
_LEVEL_ORDER = {"red": 0, "orange": 1, "watch": 2, None: 3}


@dataclass
class ImpactRow:
    node_id: str
    distance: int
    direction: str  # changed | caller | callee
    via: str | None  # edge type that reached the node
    flag: str | None
    reason: str | None
    path: str | None
    start_line: int | None
    flagged_node: str | None = None  # where the effective flag sits (node or ancestor)


@dataclass
class ImpactResult:
    changed: list[str]
    rows: list[ImpactRow] = field(default_factory=list)
    unresolved_out: int = 0
    deleted: list[str] = field(default_factory=list)  # changed nodes that no longer exist


def changes_from_git(ctx) -> dict[str, str]:
    """node id -> 'added' | 'modified' | 'deleted', between HEAD and the working tree."""
    out: dict[str, str] = {}
    for rel_path in gitutil.changed_files(ctx.root):
        if not in_scope(ctx, rel_path):
            continue
        old_text = gitutil.show_file(ctx.root, "HEAD", rel_path)
        old = {n.id: n for n in parse_text(ctx, old_text, rel_path).nodes} if old_text else {}
        disk = ctx.root / rel_path
        new = {}
        if disk.is_file():
            text = disk.read_text(encoding="utf-8", errors="replace")
            new = {n.id: n for n in parse_text(ctx, text, rel_path).nodes}
        for node_id, node in new.items():
            if node_id not in old:
                out[node_id] = "added"
            elif old[node_id].content_hash != node.content_hash:
                out[node_id] = "modified"
        for node_id in old:
            if node_id not in new:
                out[node_id] = "deleted"
    return out


def changed_nodes_from_git(ctx) -> tuple[list[str], dict[str, tuple[str, int]]]:
    """Nodes that differ between HEAD and the working tree, for files in the scope.

    Returns the node ids and, for nodes that exist only at HEAD (deleted), their path and line.
    """
    changed: list[str] = []
    deleted_info: dict[str, tuple[str, int]] = {}
    for rel_path in gitutil.changed_files(ctx.root):
        if not in_scope(ctx, rel_path):
            continue
        old_text = gitutil.show_file(ctx.root, "HEAD", rel_path)
        old = {n.id: n for n in parse_text(ctx, old_text, rel_path).nodes} if old_text else {}
        disk = ctx.root / rel_path
        new: dict = {}
        if disk.is_file():
            try:
                new_text = disk.read_text(encoding="utf-8", errors="replace")
            except OSError:
                new_text = None
            if new_text is not None:
                new = {n.id: n for n in parse_text(ctx, new_text, rel_path).nodes}
        for node_id, node in new.items():
            before = old.get(node_id)
            if before is None or before.content_hash != node.content_hash:
                changed.append(node_id)
        for node_id, node in old.items():
            if node_id not in new:
                changed.append(node_id)
                deleted_info[node_id] = (rel_path, node.start_line)
    return changed, deleted_info


def impact(ctx, targets: list[str] | None, hops: int = 2) -> ImpactResult:
    deleted_info: dict[str, tuple[str, int]] = {}
    if targets is None:
        changed, deleted_info = changed_nodes_from_git(ctx)
    else:
        changed = []
        for target in targets:
            _, ids = query.resolve_target(ctx, target)
            changed.extend(ids)
    changed = list(dict.fromkeys(changed))
    return impact_of_nodes(ctx, changed, hops=hops, deleted_info=deleted_info)


def impact_of_nodes(
    ctx,
    changed: list[str],
    *,
    hops: int = 2,
    deleted_info: dict | None = None,
    flagged_only: bool = False,
) -> ImpactResult:
    """`flagged_only`: rows for flagged nodes only (the post-edit hook, which names flagged
    callers): a hub's thousands of unflagged callers cost no node lookups."""
    deleted_info = deleted_info or {}
    conn, branch = ctx.conn, ctx.branch
    flags = query.all_flags(ctx)
    result = ImpactResult(changed=changed)

    distance: dict[str, tuple[int, str, str | None]] = {}
    queue: deque[str] = deque()
    for node_id in changed:
        distance[node_id] = (0, "changed", None)
        queue.append(node_id)
    marks = ",".join("?" * len(_WALK_TYPES))
    while queue:
        current = queue.popleft()
        d = distance[current][0]
        if d >= hops:
            continue
        rows = conn.execute(
            f"SELECT source, type FROM edges WHERE branch = ? AND target = ? "
            f"AND type IN ({marks}) AND valid_to IS NULL ORDER BY +source, +type",
            (branch, current, *_WALK_TYPES),
        ).fetchall()
        for r in rows:
            source = r["source"]
            if source in distance or not query.is_internal(source):
                continue
            distance[source] = (d + 1, "caller", r["type"])
            queue.append(source)

    for node_id in changed:
        for callee in query.callees(ctx, node_id):
            if callee not in distance:
                distance[callee] = (1, "callee", "calls")

    for node_id, (dist, direction, via) in distance.items():
        if flagged_only and query.effective_flag(ctx, node_id, flags) is None:
            continue
        info = query.node(ctx, node_id)
        if info is None:
            if node_id in deleted_info:
                path, line = deleted_info[node_id]
                result.deleted.append(node_id)
            else:
                continue  # external or unresolved: never part of the result
        else:
            path, line = info["path"], info["start_line"]
        flag = query.effective_flag(ctx, node_id, flags) if info else None
        result.rows.append(
            ImpactRow(
                node_id=node_id,
                distance=dist,
                direction=direction,
                via=via,
                flag=flag.level if flag else None,
                reason=flag.reason if flag else None,
                path=path,
                start_line=line,
                flagged_node=flag.node_id if flag else None,
            )
        )
    result.rows.sort(key=lambda r: (_LEVEL_ORDER[r.flag], r.distance, r.node_id))

    if changed:
        ids = list(changed)
        total = 0
        for i in range(0, len(ids), 500):
            chunk = ids[i : i + 500]
            m = ",".join("?" * len(chunk))
            total += conn.execute(
                f"SELECT count(*) FROM edges WHERE branch = ? AND valid_to IS NULL "
                f"AND type = 'calls' AND target LIKE 'unresolved:%' AND source IN ({m})",
                (branch, *chunk),
            ).fetchone()[0]
        result.unresolved_out = total
    return result
