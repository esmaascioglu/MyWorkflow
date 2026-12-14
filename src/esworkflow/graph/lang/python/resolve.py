"""Pass 2: turn raw references into edges, once every node id of the index is known.

Rule: never guess. A target that the rules cannot resolve becomes an `unresolved:` node.
"""

from __future__ import annotations

import builtins
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field

from esworkflow.graph.model import UNRESOLVED_PREFIX, Binding, Edge, ParsedFile, RawRef

BUILTIN_NAMES = frozenset(dir(builtins))
_MAX_TEXT = 120
_KIND_RANK = {"module": 3, "class": 2, "function": 1}
_DEF_KINDS = ("class", "function", "method")

INTERNAL, EXTERNAL, CONST, UNKNOWN = "internal", "external", "const", "unknown"


def unresolved_id(text: str) -> str:
    return UNRESOLVED_PREFIX + " ".join(text.split())[:_MAX_TEXT]


@dataclass
class Resolution:
    edges: list[Edge]
    external: dict[str, str] = field(default_factory=dict)  # id -> kind
    unresolved: set[str] = field(default_factory=set)


ModuleLookup = Callable[[str], ParsedFile | None]


class _Resolver:
    def __init__(
        self,
        parsed: list[ParsedFile],
        known: Mapping[str, str] | set[str],
        lookup_module: ModuleLookup | None,
    ):
        self.files: dict[str, ParsedFile | None] = {p.module_id: p for p in parsed}
        self.lookup_module = lookup_module
        kinds: dict[str, str] = {}
        if isinstance(known, Mapping):
            kinds.update(known)
        else:
            kinds.update({node_id: "" for node_id in known})
        for pf in parsed:
            for node in pf.nodes:
                if node.id in kinds:
                    kinds[node.id] = node.kind
        self.kinds = kinds
        self.top_level = {nid.split(".")[0] for nid, kind in kinds.items() if kind == "module"}
        self._bases: dict[str, list[str]] = {}
        self.external: dict[str, str] = {}
        self.unresolved: set[str] = set()

    # ---- lookups -------------------------------------------------------------------------

    def _file(self, module_id: str) -> ParsedFile | None:
        if module_id not in self.files:
            self.files[module_id] = self.lookup_module(module_id) if self.lookup_module else None
        return self.files[module_id]

    def _module_of(self, node_id: str) -> str | None:
        parts = node_id.split(".")
        for i in range(len(parts), 0, -1):
            prefix = ".".join(parts[:i])
            if self.kinds.get(prefix) == "module":
                return prefix
        return None

    def _module_binding(self, module_id: str, name: str) -> Binding | None:
        pf = self._file(module_id)
        if pf is None:
            return None
        return pf.bindings.get(module_id, {}).get(name)

    def bases(self, class_id: str) -> list[str]:
        if class_id in self._bases:
            return self._bases[class_id]
        self._bases[class_id] = []  # cycle guard
        module = self._module_of(class_id)
        pf = self._file(module) if module else None
        found: list[str] = []
        if pf is not None:
            for ref in pf.raw_refs:
                if ref.kind == "inherits" and ref.source == class_id and ref.form == "chain":
                    status, target = self.resolve_chain(ref.parts, ref.scopes, pf)
                    if status == INTERNAL and self.kinds.get(target) == "class":
                        found.append(target)
        self._bases[class_id] = found
        return found

    def mro_lookup(self, class_id: str, name: str, seen: set[str] | None = None) -> str | None:
        """`name` in the class, else in its indexed bases, depth first, left to right."""
        seen = seen if seen is not None else set()
        if class_id in seen:
            return None
        seen.add(class_id)
        candidate = f"{class_id}.{name}"
        if candidate in self.kinds:
            return candidate
        for base in self.bases(class_id):
            found = self.mro_lookup(base, name, seen)
            if found:
                return found
        return None

    def classify(self, cand: str, depth: int = 0) -> tuple[str, str]:
        if cand in self.kinds:
            return INTERNAL, cand
        parts = cand.split(".")
        for i in range(len(parts) - 1, 0, -1):
            prefix = ".".join(parts[:i])
            if prefix not in self.kinds:
                continue
            rest = parts[i:]
            kind = self.kinds[prefix]
            if kind == "class" and len(rest) == 1:
                found = self.mro_lookup(prefix, rest[0])
                if found:
                    return INTERNAL, found
            elif kind == "module" and depth < 5:
                binding = self._module_binding(prefix, rest[0])
                if binding is not None and binding.kind == "id":
                    target = ".".join([binding.value, *rest[1:]])
                    if target != cand:
                        return self.classify(target, depth + 1)
                elif binding is not None and binding.kind == "const":
                    return (CONST if len(rest) == 1 else UNKNOWN), prefix
            break
        if parts[0] not in self.top_level:
            return EXTERNAL, cand
        return UNKNOWN, cand

    def _lookup(self, name: str, scopes: tuple[str, ...], pf: ParsedFile):
        for index, key in enumerate(scopes):
            binding = pf.bindings.get(key, {}).get(name)
            if binding is not None:
                return binding, index
        return None, -1

    def resolve_chain(self, parts, scopes, pf: ParsedFile, depth: int = 0) -> tuple[str, str]:
        first, rest = parts[0], list(parts[1:])
        binding, index = self._lookup(first, scopes, pf)
        if binding is None:
            if first in BUILTIN_NAMES:
                return EXTERNAL, ".".join(["builtins", *parts])
            return UNKNOWN, ""
        if binding.kind == "local":
            return UNKNOWN, ""
        if binding.kind == "const":
            return (CONST if not rest else UNKNOWN), binding.value
        if binding.kind == "inst":
            if len(rest) != 1 or depth > 3:
                return UNKNOWN, ""
            status, cls = self.resolve_chain(
                binding.value.split("."), scopes[index:], pf, depth + 1
            )
            if status == INTERNAL and self.kinds.get(cls) == "class":
                found = self.mro_lookup(cls, rest[0])
                if found:
                    return INTERNAL, found
            return UNKNOWN, ""
        return self.classify(".".join([binding.value, *rest]))

    # ---- edges ---------------------------------------------------------------------------

    def _external(self, node_id: str, kind: str) -> str:
        old = self.external.get(node_id)
        if old is None or _KIND_RANK[kind] > _KIND_RANK[old]:
            self.external[node_id] = kind
        return node_id

    def _unresolved(self, text: str) -> str:
        node_id = unresolved_id(text)
        self.unresolved.add(node_id)
        return node_id

    def edges_for(self, pf: ParsedFile) -> Iterable[tuple[str, str, str, int]]:
        """(source, target, type, line) in source order."""
        for node in pf.nodes:
            if node.parent is not None:
                yield node.parent, node.id, "contains", node.start_line
        seen_imports: set[tuple[str, str, int]] = set()
        for ref in pf.raw_refs:
            for target, edge_type in self._resolve_ref(ref, pf):
                if edge_type == "imports":
                    key = (ref.source, target, ref.line)
                    if key in seen_imports:
                        continue
                    seen_imports.add(key)
                yield ref.source, target, edge_type, ref.line

    def _resolve_ref(self, ref: RawRef, pf: ParsedFile) -> list[tuple[str, str]]:
        if ref.kind == "import":
            return [(self._import_target(ref), "imports")]
        if ref.kind == "inherits":
            if ref.form == "chain":
                status, target = self.resolve_chain(ref.parts, ref.scopes, pf)
                if status == INTERNAL:
                    return [(target, "inherits")]
                if status == EXTERNAL:
                    return [(self._external(target, "class"), "inherits")]
            return [(self._unresolved(ref.text), "inherits")]
        if ref.kind == "call":
            return self._call(ref, pf)
        return self._reference(ref, pf)  # 'reference' | 'decorator'

    def _import_target(self, ref: RawRef) -> str:
        if ref.form != "module":
            return self._unresolved(ref.text)
        for candidate in ref.parts:
            if self.kinds.get(candidate) == "module":
                return candidate
        base = ref.parts[-1]
        if base.split(".")[0] not in self.top_level:
            return self._external(base, "module")
        return self._unresolved(base)

    def _self_or_super(self, ref: RawRef) -> str | None:
        if not ref.cls_id:
            return None
        if ref.form == "self":
            return self.mro_lookup(ref.cls_id, ref.parts[1])
        for base in self.bases(ref.cls_id):  # super()
            found = self.mro_lookup(base, ref.parts[0])
            if found:
                return found
        return None

    def _call(self, ref: RawRef, pf: ParsedFile) -> list[tuple[str, str]]:
        if ref.form in ("self", "super"):
            found = self._self_or_super(ref)
            return [(found or self._unresolved(ref.text), "calls")]
        if ref.form == "opaque":
            return [(self._unresolved(ref.text), "calls")]
        status, target = self.resolve_chain(ref.parts, ref.scopes, pf)
        if status == INTERNAL:
            return [(target, "calls")]
        if status == EXTERNAL:
            return [(self._external(target, "function"), "calls")]
        out = [(self._unresolved(ref.text), "calls")]
        if target and self.kinds.get(target) == "module":  # method of a module-level constant
            out.append((target, "references"))
        return out

    def _reference(self, ref: RawRef, pf: ParsedFile) -> list[tuple[str, str]]:
        if ref.form == "self":
            found = self._self_or_super(ref)
            return [(found, "references")] if found else []
        if ref.form != "chain":
            return []
        status, target = self.resolve_chain(ref.parts, ref.scopes, pf)
        if status == INTERNAL and self.kinds.get(target) in _DEF_KINDS:
            return [(target, "references")]
        if ref.kind == "reference" and status in (CONST, UNKNOWN) and target:
            if self.kinds.get(target) == "module":
                return [(target, "references")]
        return []


def resolve_full(
    parsed: list[ParsedFile],
    known_ids: Mapping[str, str] | set[str],
    *,
    lookup_module: ModuleLookup | None = None,
    **_options,
) -> Resolution:
    """Resolve the raw references of `parsed`.

    `known_ids` holds every node id of the index after pass 1 (a mapping to the node kind, or a
    plain set when all files are in `parsed`). `lookup_module` returns the parsed file of a module
    that is not in `parsed`; it is needed for base classes and re-exports in other files. Options
    for other language families (module paths, path aliases) are ignored.
    """
    resolver = _Resolver(parsed, known_ids, lookup_module)
    edges: list[Edge] = []
    counts: dict[tuple[str, str, str], int] = {}
    for pf in parsed:
        if pf.error:
            continue
        for source, target, edge_type, line in resolver.edges_for(pf):
            key = (source, target, edge_type)
            n = counts.get(key, 0)
            counts[key] = n + 1
            edges.append(Edge(source, target, edge_type, n, pf.path, line))
    return Resolution(edges=edges, external=resolver.external, unresolved=resolver.unresolved)


def resolve(parsed: list[ParsedFile], known_ids: set[str]) -> list[Edge]:
    return resolve_full(parsed, known_ids).edges
