"""Pass 2 for TypeScript and JavaScript: import paths, exports, re-exports, this and super.

Rule: never guess. A target the rules cannot prove becomes an `unresolved:` node. Standard
library only: resolution reads the parsed files, never the grammars.

The rules are those of the sprint 5 plan, section 6 ("Resolution"):

1. A relative specifier is resolved against the importing file's folder: the exact path when it
   has a known extension; for `.js`, `.jsx`, `.mjs` and `.cjs` the TypeScript file of the same
   name; the path plus each extension; `<path>/index` plus each extension. The file must be in
   the index.
2. A specifier that matches a path alias of the governing tsconfig.json is resolved by rule 1 on
   the alias target (`aliases`).
3. Any other bare specifier is external: `npm:<specifier>`; `node:fs` stays `node:fs`.
4. Named and default imports follow the exports, through re-exports, for at most 5 hops. A name
   that two `export *` sources could provide is ambiguous: `unresolved:`.
5. `this.m()` and `super.m()` use the class and its internal bases (as Python).
6. Calls through an `inst` binding use the class the local was created from.
7. Global names become `js:<name>` externals.
8. `require` binds like an import; `module.exports` is not an export.
"""

from __future__ import annotations

import posixpath
from collections.abc import Callable, Mapping

from esworkflow.graph.lang.python.resolve import (
    CONST,
    EXTERNAL,
    INTERNAL,
    UNKNOWN,
    Resolution,
    _Resolver,
)
from esworkflow.graph.model import Binding, Edge, ParsedFile, RawRef

EXPORTS = "#exports"  # scope key suffix of a module's exports
IMPORT_SEP = "\x00"  # `imp` binding value: <specifier>\0<name>
MAX_HOPS = 5

TS_EXTENSIONS = (".ts", ".mts", ".cts", ".tsx", ".js", ".jsx", ".mjs", ".cjs")
_JS_TO_TS = {".js": (".ts", ".tsx"), ".jsx": (".tsx",), ".mjs": (".mts",), ".cjs": (".cts",)}
GLOBALS = frozenset(
    "console Math JSON Object Array Promise Map Set Symbol Reflect Date Error Number String "
    "Boolean setTimeout clearTimeout queueMicrotask structuredClone globalThis window document "
    "process".split()
)
_EXTERNAL_PREFIXES = ("npm:", "node:", "js:")

# aliases(importing path, specifier) -> None when the specifier is no alias, else the candidate
# repository paths of its targets, in order (an empty list: an alias whose targets are not
# followed, which stays unresolved).
AliasLookup = Callable[[str, str], "list[str] | None"]


def candidate_paths(base: str) -> list[str]:
    """Repository paths a module path may name (rule 1), in order. `base` is normalized."""
    out: list[str] = []
    stem, ext = posixpath.splitext(base)
    if ext in TS_EXTENSIONS:
        out.append(base)
        out += [stem + e for e in _JS_TO_TS.get(ext, ())]
    out += [base + e for e in TS_EXTENSIONS]
    out += [f"{base}/index{e}" for e in TS_EXTENSIONS]
    return out


def relative_base(from_path: str, spec: str) -> str | None:
    """`./money` imported by `src/api/client.js` -> `src/money`; None outside the repository."""
    joined = posixpath.normpath(posixpath.join(posixpath.dirname(from_path), spec))
    if joined.startswith("../") or joined == ".." or joined.startswith("/"):
        return None
    return joined


class _WithParsed:
    """Kinds of the parsed files first, then the lookup-only view of the index."""

    def __init__(self, known, parsed: list[ParsedFile]):
        self.known = known
        self.own = {n.id: n.kind for pf in parsed for n in pf.nodes}

    def get(self, node_id, default=None):
        if node_id in self.own:
            return self.own[node_id]
        return self.known.get(node_id, default)

    def __contains__(self, node_id) -> bool:
        return self.get(node_id) is not None

    def __getitem__(self, node_id):
        found = self.get(node_id)
        if found is None:
            raise KeyError(node_id)
        return found


class _TsResolver(_Resolver):
    def __init__(
        self,
        parsed: list[ParsedFile],
        known,
        lookup_module,
        module_paths: Mapping[str, str] | Callable[[], Mapping[str, str]] | None,
        aliases: AliasLookup | None,
    ):
        if hasattr(known, "get") and not isinstance(known, Mapping):
            # A lookup-only view of the index (large repositories): never copied or iterated.
            super().__init__(parsed, {}, lookup_module)
            self.kinds = _WithParsed(known, parsed)
        else:
            super().__init__(parsed, known, lookup_module)
        self._paths_source = module_paths
        self._paths: Mapping[str, str] | None = None
        self.aliases = aliases
        self._own = {pf.path: pf.module_id for pf in parsed}

    # ---- module paths ---------------------------------------------------------------------

    def module_at(self, path: str) -> str | None:
        """The module id of an indexed file, by repository path."""
        if path in self._own:
            return self._own[path]
        if self._paths is None:
            source = self._paths_source
            self._paths = (source() if callable(source) else source) or {}
        return self._paths.get(path)

    def resolve_spec(self, from_path: str, spec: str) -> tuple[str, str]:
        """(INTERNAL, module id) | (EXTERNAL, npm:/node: id) | (UNKNOWN, '')."""
        if self.aliases is not None:
            targets = self.aliases(from_path, spec)
            if targets is not None:
                for base in targets:
                    for path in candidate_paths(base):
                        module = self.module_at(path)
                        if module is not None:
                            return INTERNAL, module
                return UNKNOWN, ""
        if spec.startswith(("./", "../")) or spec in (".", ".."):
            base = relative_base(from_path, spec)
            if base is not None:
                for path in candidate_paths(base):
                    module = self.module_at(path)
                    if module is not None:
                        return INTERNAL, module
            return UNKNOWN, ""
        if not spec or spec.startswith("/") or "://" in spec:
            return UNKNOWN, ""
        if spec.startswith("node:"):
            return EXTERNAL, spec
        return EXTERNAL, "npm:" + spec

    # ---- bindings and exports -------------------------------------------------------------

    def resolve_import(self, pf: ParsedFile, value: str, hops: int) -> tuple[str, str]:
        spec, _, name = value.partition(IMPORT_SEP)
        status, module = self.resolve_spec(pf.path, spec)
        if status == EXTERNAL:
            # A default import of a package stands for the package (`import React from 'react'`).
            return EXTERNAL, module if name in ("*", "default") else f"{module}.{name}"
        if status != INTERNAL:
            return UNKNOWN, ""
        if name == "*":
            return INTERNAL, module
        return self.export_lookup(module, name, hops + 1)

    def binding_target(self, pf: ParsedFile, binding: Binding, hops: int) -> tuple[str, str]:
        if hops > MAX_HOPS:
            return UNKNOWN, ""
        if binding.kind == "id":
            return self.classify(binding.value, hops)
        if binding.kind == "imp":
            return self.resolve_import(pf, binding.value, hops)
        if binding.kind == "const":
            return CONST, binding.value
        if binding.kind in ("ref", "alias"):
            # export { a as b }, const b = a: the module's own binding `a`. An alias of a name
            # the module does not bind (a global) is a constant of the module.
            local = pf.bindings.get(pf.module_id, {}).get(binding.value)
            if local is not None:
                return self.binding_target(pf, local, hops + 1)
            return (CONST, pf.module_id) if binding.kind == "alias" else (UNKNOWN, "")
        return UNKNOWN, ""

    def export_lookup(self, module_id: str, name: str, hops: int) -> tuple[str, str]:
        """What `name`, exported by `module_id`, stands for."""
        if hops > MAX_HOPS:
            return UNKNOWN, ""
        pf = self._file(module_id)
        if pf is None or pf.language == "python":
            return UNKNOWN, ""
        exports = pf.bindings.get(module_id + EXPORTS, {})
        binding = exports.get(name)
        if binding is not None and binding.kind != "star":
            return self.binding_target(pf, binding, hops)
        if name == "default":
            return UNKNOWN, ""  # `export *` never re-exports a default
        found: set[tuple[str, str]] = set()
        for star in (b for b in exports.values() if b.kind == "star"):
            status, target = self.resolve_spec(pf.path, star.value)
            if status == EXTERNAL:
                found.add((EXTERNAL, "?" + target))  # a package could provide the name
            elif status == INTERNAL:
                result = self.export_lookup(target, name, hops + 1)
                if result[0] in (INTERNAL, EXTERNAL):
                    found.add(result)
        if len(found) == 1:
            status, target = next(iter(found))
            if not target.startswith("?"):
                return status, target
        return UNKNOWN, ""  # not exported, or ambiguous

    def classify(self, cand: str, depth: int = 0) -> tuple[str, str]:
        if cand in self.kinds:
            return INTERNAL, cand
        if cand.startswith(_EXTERNAL_PREFIXES):
            return EXTERNAL, cand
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
            elif kind == "module" and depth <= MAX_HOPS:
                status, target = self.export_lookup(prefix, rest[0], depth + 1)
                if status == INTERNAL:
                    full = ".".join([target, *rest[1:]])
                    return (INTERNAL, full) if not rest[1:] else self.classify(full, depth + 1)
                if status == EXTERNAL:
                    return EXTERNAL, ".".join([target, *rest[1:]])
                if status == CONST:
                    return (CONST if len(rest) == 1 else UNKNOWN), prefix
            break
        return UNKNOWN, cand

    def resolve_chain(self, parts, scopes, pf: ParsedFile, depth: int = 0) -> tuple[str, str]:
        first, rest = parts[0], list(parts[1:])
        binding, index = self._lookup(first, scopes, pf)
        if binding is None:
            if first in GLOBALS:
                return EXTERNAL, "js:" + ".".join(parts)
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
        status, target = self.binding_target(pf, binding, 0)
        if status == INTERNAL:
            return (INTERNAL, target) if not rest else self.classify(".".join([target, *rest]))
        if status == EXTERNAL:
            return EXTERNAL, ".".join([target, *rest])
        if status == CONST:
            return (CONST if not rest else UNKNOWN), target
        return UNKNOWN, ""

    def _resolve_ref(self, ref: RawRef, pf: ParsedFile) -> list[tuple[str, str]]:
        if ref.kind == "import":
            status, target = self.resolve_spec(pf.path, ref.parts[0])
            if status == INTERNAL:
                return [(target, "imports")]
            if status == EXTERNAL:
                return [(self._external(target, "module"), "imports")]
            return [(self._unresolved(ref.text), "imports")]
        return super()._resolve_ref(ref, pf)


def resolve_full(
    parsed: list[ParsedFile],
    known_ids,
    *,
    lookup_module=None,
    module_paths=None,
    aliases: AliasLookup | None = None,
    **_options,
) -> Resolution:
    """Resolve the raw references of TypeScript and JavaScript files.

    `module_paths` maps the repository path of every indexed file to its module id (or is a
    function that returns that mapping, called when first needed); without it only the files in
    `parsed` can be imported. `aliases` answers rule 2.
    """
    resolver = _TsResolver(parsed, known_ids, lookup_module, module_paths, aliases)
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
