"""Plain data types of the code graph."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field

NODE_KINDS = ("module", "class", "function", "method", "unresolved")
EDGE_TYPES = ("contains", "imports", "calls", "inherits", "references")
UNRESOLVED_PREFIX = "unresolved:"


def content_hash(text: str) -> str:
    return "sha1:" + hashlib.sha1(text.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Node:
    id: str
    kind: str
    path: str
    start_line: int
    end_line: int
    text: str
    doc: str | None
    content_hash: str
    parent: str | None = None  # the node that `contains` this one
    source_kind: str | None = None  # language construct: 'interface', 'arrow', ... (None: plain)


@dataclass(frozen=True)
class Edge:
    source: str
    target: str
    type: str
    key: int
    path: str | None
    line: int | None


@dataclass(frozen=True)
class Binding:
    """What a name means in one scope.

    kind: 'id'     value is a dotted candidate id (import or definition)
          'local'  a local variable or parameter: never resolved further
          'const'  a module-level variable; value is the module id
          'inst'   a local assigned once from a call; value is the dotted call expression
    """

    kind: str
    value: str = ""


@dataclass(frozen=True)
class RawRef:
    """A reference collected in pass 1, resolved in pass 2 once all node ids are known.

    kind: 'call' | 'reference' | 'decorator' | 'inherits' | 'import'
    form: 'chain'  parts is a dotted name chain (`u.clamp` -> ('u', 'clamp'))
          'self'   parts is ('self'|'cls', name) inside class `cls_id`
          'super'  parts is (name,) for `super().name`, inside class `cls_id`
          'opaque' anything else; only `text` is known
          'module' (imports) parts are candidate module ids, best first
    """

    kind: str
    source: str
    form: str
    parts: tuple[str, ...]
    text: str
    scopes: tuple[str, ...]
    line: int
    cls_id: str | None = None


@dataclass(frozen=True)
class ParsedFile:
    path: str
    module_id: str
    nodes: list[Node]
    raw_refs: list[RawRef]
    error: str | None
    bindings: dict[str, dict[str, Binding]] = field(default_factory=dict)
    collisions: int = 0
    language: str = "python"
