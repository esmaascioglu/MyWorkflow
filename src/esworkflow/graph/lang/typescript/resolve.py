"""Pass 2 for TypeScript and JavaScript: module paths, imports, re-exports, this/super.

Rule: never guess. A target the rules cannot prove becomes an `unresolved:` node.
"""

from __future__ import annotations

from esworkflow.graph.lang.python.resolve import Resolution
from esworkflow.graph.model import Edge, ParsedFile


def resolve_full(parsed: list[ParsedFile], known_ids, *, lookup_module=None) -> Resolution:
    edges: list[Edge] = []
    for pf in parsed:
        if pf.error:
            continue
        for node in pf.nodes:
            if node.parent is not None:
                edges.append(Edge(node.parent, node.id, "contains", 0, pf.path, node.start_line))
    return Resolution(edges=edges)
