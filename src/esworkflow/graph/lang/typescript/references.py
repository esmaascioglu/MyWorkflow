"""Pass 1, second half: bindings and raw references of a TypeScript or JavaScript file.

`queries/references.scm` finds the places (scopes, imports, exports, calls, declarations, class
heritage, JSX elements); this module reads the small subtree of each place and gives it its
owner node (the innermost definition around it), its scopes and its class, all from byte ranges.

Binding kinds (see `resolve.py`): `id` (a node id), `imp` (`<specifier>\\0<name>`, name `*` for
a namespace, `default` for a default import), `const`, `local`, `inst` (as in Python). The
module's exports live in the scope `<module id>#exports`, with two more kinds: `ref` (a local
name of the module) and `star` (`export * from <specifier>`).
"""

from __future__ import annotations

from bisect import bisect_right

from esworkflow.graph.lang import treesitter
from esworkflow.graph.lang.typescript.extract import QUERY
from esworkflow.graph.lang.typescript.resolve import EXPORTS, IMPORT_SEP
from esworkflow.graph.model import Binding, RawRef

FOLDER = "typescript"
_PATTERN_SKIP = ("type_annotation", "accessibility_modifier", "override_modifier", "readonly")
_ANONYMOUS = ("function_expression", "generator_function", "arrow_function", "class")
_CHAIN_PARTS = ("identifier", "property_identifier", "private_property_identifier", "this", "super")


class _Ranges:
    """Nested byte ranges; `chain(pos)` gives the payloads of the ranges around `pos`, innermost
    first."""

    def __init__(self, items: list[tuple[int, int, object]]):
        items = sorted(items, key=lambda r: (r[0], -r[1]))
        self.starts = [r[0] for r in items]
        self.items = items
        self.parent: list[int] = []
        stack: list[int] = []
        for i, (start, _end, _p) in enumerate(items):
            while stack and items[stack[-1]][1] <= start:
                stack.pop()
            self.parent.append(stack[-1] if stack else -1)
            stack.append(i)

    def chain(self, pos: int) -> list[object]:
        i = bisect_right(self.starts, pos) - 1
        while i >= 0 and self.items[i][1] <= pos:
            i = self.parent[i]
        out = []
        while i >= 0:
            out.append(self.items[i][2])
            i = self.parent[i]
        return out


def _string_value(node) -> str | None:
    """The text of a plain string literal (`'x'`, `"x"`); None for anything else."""
    if node is None or node.type != "string":
        return None
    fragments = [c for c in node.named_children if c.type == "string_fragment"]
    if len(fragments) > 1 or any(c.type == "escape_sequence" for c in node.named_children):
        return None
    return fragments[0].text.decode("utf-8", "replace") if fragments else ""


def _has_keyword(node, word: str) -> bool:
    return any(not c.is_named and c.type == word for c in node.children)


def pattern_names(node) -> list[str]:
    """Names a binding pattern introduces: `a`, `{ a, b: c, ...d }`, `[e = 1, f]`, parameters."""
    if node is None:
        return []
    t = node.type
    if t in ("identifier", "shorthand_property_identifier_pattern"):
        return [node.text.decode("utf-8", "replace")]
    if t in _PATTERN_SKIP:
        return []
    if t == "pair_pattern":
        return pattern_names(node.child_by_field_name("value"))
    if t in ("assignment_pattern", "object_assignment_pattern"):
        return pattern_names(node.child_by_field_name("left"))
    if t in ("required_parameter", "optional_parameter"):
        return pattern_names(node.child_by_field_name("pattern"))
    if t in ("object_pattern", "array_pattern", "rest_pattern", "formal_parameters"):
        return [name for child in node.named_children for name in pattern_names(child)]
    return []


def member_chain(node) -> list[str] | None:
    """`a.b.c` -> ['a', 'b', 'c'] (also `this.#m`, `super.m`); None for anything else."""
    if node is None:
        return None
    if node.type in ("identifier", "this", "super", "property_identifier"):
        return [node.text.decode("utf-8", "replace")]
    if node.type in ("member_expression", "nested_identifier"):
        obj = node.child_by_field_name("object") or (node.named_children or [None])[0]
        prop = node.child_by_field_name("property") or (node.named_children or [None])[-1]
        if prop is None or prop.type not in _CHAIN_PARTS:
            return None
        head = member_chain(obj)
        return None if head is None else [*head, prop.text.decode("utf-8", "replace")]
    return None


class Collector:
    """Bindings and raw references of one file; `placed` is every definition with its node id
    (`(def, node id)` from `extract.build_nodes`)."""

    def __init__(self, extractor, root, placed):
        self.x = extractor
        self.root = root
        self.module_id = extractor.module_id
        self.bindings: dict[str, dict[str, Binding]] = {self.module_id: {}, self._exports: {}}
        self.refs: list[RawRef] = []
        self.node_of_tree: dict[int, str] = {}  # tree node id (definition or its body) -> id
        defs_ranges, class_ranges = [], []
        for d, node_id in placed:
            self.node_of_tree[d.tree_node.id] = node_id
            self.node_of_tree[d.body.id] = node_id
            defs_ranges.append((d.tree_node.start_byte, d.tree_node.end_byte, node_id))
            if d.source_kind == "class":
                class_ranges.append((d.body.start_byte, d.body.end_byte, node_id))
        self.defs = _Ranges(defs_ranges)
        self.classes = _Ranges(class_ranges)
        self.placed = placed

    @property
    def _exports(self) -> str:
        return self.module_id + EXPORTS

    # ---- positions ------------------------------------------------------------------------

    def owner(self, pos: int) -> str:
        chain = self.defs.chain(pos)
        return chain[0] if chain else self.module_id

    def scopes(self, pos: int) -> tuple[str, ...]:
        return (*self.scope_ranges.chain(pos), self.module_id)

    def cls(self, pos: int) -> str | None:
        chain = self.classes.chain(pos)
        return chain[0] if chain else None

    def text(self, node) -> str:
        return " ".join(node.text.decode("utf-8", "replace").split())

    def line(self, node) -> int:
        return node.start_point[0] + 1

    # ---- the run --------------------------------------------------------------------------

    def run(self) -> None:
        caps = treesitter.captures(treesitter.query(self.x.grammar, FOLDER, QUERY), self.root)
        self._scopes(caps.get("scope", []))
        self._definitions()
        for node in caps.get("import", []):
            self._import(node)
        for node in caps.get("export", []):
            self._export(node)
        for node in caps.get("params", []):
            self._bind_all(pattern_names(node), node.start_byte, Binding("local"))
        for node in caps.get("param", []):
            self._bind_all(pattern_names(node), node.start_byte, Binding("local"))
        for node in caps.get("decl", []):
            self._declarator(node)
        for node in caps.get("heritage", []):
            self._heritage(node)
        for node in caps.get("callee", []):
            self._call(node)
        for node in caps.get("jsx", []):
            self._jsx(node)
        self.refs.sort(key=lambda r: (r.line, r.kind))

    def _scopes(self, nodes) -> None:
        ranges, pseudo = [], 0
        for node in nodes:
            key = self.node_of_tree.get(node.id)
            if key is None:  # an anonymous function: its own scope, its calls go to the owner
                pseudo += 1
                key = f"{self.owner(node.start_byte)}#{pseudo}"
            self.bindings.setdefault(key, {})
            ranges.append((node.start_byte, node.end_byte, key))
        self.scope_ranges = _Ranges(ranges)

    def _scope_of(self, pos: int) -> str:
        return self.scopes(pos)[0]

    def _bind_all(self, names, pos: int, binding: Binding) -> None:
        table = self.bindings[self._scope_of(pos)]
        for name in names:
            table[name] = binding

    def _definitions(self) -> None:
        """Named functions and classes bind their name in the enclosing scope (methods and class
        properties do not: they are reached through `this`)."""
        for d, node_id in self.placed:
            if d.kind == "method" or d.tree_node.type == "variable_declarator":
                continue  # const definitions are bound by their declarator
            if d.tree_node.type in _ANONYMOUS and d.tree_node.child_by_field_name("name") is None:
                continue  # `export default function () {}` binds no name
            # The scope around the definition, not the definition's own scope.
            chain = [k for k in self.scopes(d.tree_node.start_byte) if k != node_id]
            self.bindings[chain[0]][d.name] = Binding("id", node_id)

    # ---- imports and exports --------------------------------------------------------------

    def _import_ref(self, spec: str, node) -> None:
        self.refs.append(
            RawRef(
                "import", self.module_id, "spec", (spec,), spec, (self.module_id,), self.line(node)
            )
        )

    def _imp(self, spec: str, name: str) -> Binding:
        return Binding("imp", f"{spec}{IMPORT_SEP}{name}")

    def _import(self, node) -> None:
        if _has_keyword(node, "type"):
            return  # `import type`: a type position, no edge
        spec = _string_value(node.child_by_field_name("source"))
        table = self.bindings[self.module_id]
        for child in node.named_children:
            if child.type == "import_require_clause":  # import x = require('y')
                spec = _string_value(child.child_by_field_name("source"))
                names = [c for c in child.named_children if c.type == "identifier"]
                if spec is not None and names:
                    table[self.text(names[0])] = self._imp(spec, "*")
        if spec is None:
            return
        self._import_ref(spec, node)
        clause = next((c for c in node.named_children if c.type == "import_clause"), None)
        if clause is None:
            return
        for part in clause.named_children:
            if part.type == "identifier":
                table[self.text(part)] = self._imp(spec, "default")
            elif part.type == "namespace_import":
                ident = next((c for c in part.named_children if c.type == "identifier"), None)
                if ident is not None:
                    table[self.text(ident)] = self._imp(spec, "*")
            elif part.type == "named_imports":
                for item in part.named_children:
                    if item.type != "import_specifier" or _has_keyword(item, "type"):
                        continue
                    name = item.child_by_field_name("name")
                    alias = item.child_by_field_name("alias") or name
                    if name is not None:
                        table[self.text(alias)] = self._imp(spec, self.text(name))

    def _export(self, node) -> None:
        if _has_keyword(node, "type"):
            return  # `export type { ... }`
        exports = self.bindings[self._exports]
        spec = _string_value(node.child_by_field_name("source"))
        if spec is not None:
            self._import_ref(spec, node)
        is_default = _has_keyword(node, "default")
        declaration = node.child_by_field_name("declaration")
        value = node.child_by_field_name("value")
        if declaration is not None:
            self._export_declaration(declaration, exports, is_default)
        elif value is not None:
            self._export_default_value(value, exports)
        for child in node.named_children:
            if child.type == "export_clause":
                for item in child.named_children:
                    if item.type != "export_specifier" or _has_keyword(item, "type"):
                        continue
                    name = item.child_by_field_name("name")
                    alias = item.child_by_field_name("alias") or name
                    if name is None:
                        continue
                    if spec is not None:
                        exports[self.text(alias)] = self._imp(spec, self.text(name))
                    else:
                        exports[self.text(alias)] = Binding("ref", self.text(name))
            elif child.type == "namespace_export" and spec is not None:
                ident = next((c for c in child.named_children if c.type == "identifier"), None)
                if ident is not None:
                    exports[self.text(ident)] = self._imp(spec, "*")
        if spec is not None and not any(
            c.type in ("export_clause", "namespace_export") for c in node.named_children
        ):
            exports[f"*{len(exports)}"] = Binding("star", spec)  # export * from '...'

    def _export_declaration(self, declaration, exports, is_default: bool) -> None:
        if declaration.type in ("lexical_declaration", "variable_declaration"):
            for declarator in declaration.named_children:
                if declarator.type != "variable_declarator":
                    continue
                node_id = self.node_of_tree.get(declarator.id)
                for name in pattern_names(declarator.child_by_field_name("name")):
                    exports[name] = (
                        Binding("id", node_id) if node_id else self._module_const(declarator)
                    )
            return
        node_id = self.node_of_tree.get(declaration.id)
        if node_id is None:
            return  # type aliases, `declare` statements, overload signatures
        if is_default:
            exports["default"] = Binding("id", node_id)
        else:
            exports[node_id.rsplit(".", 1)[-1]] = Binding("id", node_id)

    def _export_default_value(self, value, exports) -> None:
        node_id = self.node_of_tree.get(value.id)
        if node_id is not None:
            exports["default"] = Binding("id", node_id)
        elif value.type == "identifier":
            exports["default"] = Binding("ref", self.text(value))
        else:
            exports["default"] = Binding("const", self.module_id)

    # ---- declarations ---------------------------------------------------------------------

    def _declarator(self, node) -> None:
        name_node = node.child_by_field_name("name")
        value = node.child_by_field_name("value")
        names = pattern_names(name_node)
        scope = self._scope_of(name_node.start_byte)
        table = self.bindings[scope]
        node_id = self.node_of_tree.get(node.id)
        if node_id is not None:  # a const function or class: a definition
            for name in names:
                table[name] = Binding("id", node_id)
            return
        spec = self._require_spec(value)
        if spec is not None:  # CommonJS: const x = require('m'), const { a } = require('m')
            if name_node.type == "identifier":
                table[names[0]] = self._imp(spec, "*")
                return
            if name_node.type == "object_pattern":
                for prop in name_node.named_children:
                    if prop.type == "shorthand_property_identifier_pattern":
                        table[self.text(prop)] = self._imp(spec, self.text(prop))
                    elif prop.type == "pair_pattern":
                        key = prop.child_by_field_name("key")
                        for name in pattern_names(prop.child_by_field_name("value")):
                            table[name] = self._imp(spec, self.text(key))
                    else:
                        for name in pattern_names(prop):
                            table[name] = Binding("local")
                return
        if scope == self.module_id:
            for name in names:
                table[name] = self._module_const(node)
            return
        declaration = node.parent
        is_const = declaration is not None and self.x.node_text(declaration.child(0)) == "const"
        inner = _unwrap_value(value)
        if is_const and name_node.type == "identifier" and inner is not None:
            target = inner.child_by_field_name(
                "constructor" if inner.type == "new_expression" else "function"
            )
            chain = (
                member_chain(target)
                if inner.type in ("new_expression", "call_expression")
                else None
            )
            if chain and chain[0] not in ("this", "super"):
                table[names[0]] = Binding("inst", ".".join(chain))
                return
        for name in names:
            table[name] = Binding("local")

    def _module_const(self, declarator) -> Binding:
        """A module-level variable that is no definition. `const a = b` (also through `as`,
        `satisfies`, parentheses and `!`) is an alias of the module's own binding `b`: a const
        is never assigned again, so calling `a` calls what `b` stands for."""
        name_node = declarator.child_by_field_name("name")
        declaration = declarator.parent
        inner = _unwrap_value(declarator.child_by_field_name("value"))
        if (
            name_node is not None
            and name_node.type == "identifier"
            and inner is not None
            and inner.type == "identifier"
            and declaration is not None
            and self.x.node_text(declaration.child(0)) == "const"
            and self.text(inner) != self.text(name_node)
        ):
            return Binding("alias", self.text(inner))
        return Binding("const", self.module_id)

    def _require_spec(self, value) -> str | None:
        """`require('m')` -> 'm'."""
        value = _unwrap_value(value)
        if value is None or value.type != "call_expression":
            return None
        fn = value.child_by_field_name("function")
        if fn is None or fn.type != "identifier" or self.text(fn) != "require":
            return None
        args = value.child_by_field_name("arguments")
        first = args.named_children[0] if args is not None and args.named_children else None
        return _string_value(first)

    # ---- references -----------------------------------------------------------------------

    def _ref(self, kind: str, node, form: str, parts, text: str, source=None, cls_id=None):
        pos = node.start_byte
        self.refs.append(
            RawRef(
                kind,
                source or self.owner(pos),
                form,
                tuple(parts),
                text,
                self.scopes(pos),
                self.line(node),
                cls_id,
            )
        )

    def _heritage(self, node) -> None:
        cls_node = node.parent
        source = self.node_of_tree.get(cls_node.id) if cls_node is not None else None
        if source is None:
            return
        extends, implements = [], []
        for child in node.named_children:
            if child.type == "extends_clause":
                value = child.child_by_field_name("value")
                if value is not None:
                    extends.append(value)
            elif child.type == "implements_clause":
                implements += child.named_children
            else:  # JavaScript: the expression after `extends`
                extends.append(child)
        for value in extends:
            chain = member_chain(value)
            if chain:
                self._ref("inherits", value, "chain", chain, self.text(value), source)
            else:
                self._ref("inherits", value, "opaque", (), self.text(value), source)
        for item in implements:
            if item.type == "generic_type":
                item = item.child_by_field_name("name") or item
            if item.type == "type_identifier":
                self._ref("reference", item, "chain", (self.text(item),), self.text(item), source)
            elif item.type == "nested_type_identifier":
                chain = self.text(item).split(".")
                self._ref("reference", item, "chain", chain, self.text(item), source)

    def _call(self, callee) -> None:
        call = callee.parent
        if callee.type == "import":  # import('m')
            args = call.child_by_field_name("arguments")
            first = args.named_children[0] if args is not None and args.named_children else None
            spec = _string_value(first)
            if spec is not None:
                self._import_ref(spec, call)
            return
        if call.type == "call_expression" and self._require_spec(call) is not None:
            self._import_ref(self._require_spec(call), call)
            return
        chain = member_chain(callee)
        text = self.text(callee)
        if chain is None:
            self._ref("call", callee, "opaque", (), text)
            return
        if chain[0] == "super":
            if len(chain) <= 2:
                parts = (chain[1],) if len(chain) == 2 else ("constructor",)
                cls_id = self.cls(callee.start_byte)
                self._ref("call", callee, "super", parts, text, cls_id=cls_id)
            else:
                self._ref("call", callee, "opaque", (), text)
            return
        if chain[0] == "this" and len(chain) == 2:
            cls_id = self.cls(callee.start_byte)
            if cls_id:
                self._ref("call", callee, "self", chain, text, cls_id=cls_id)
                return
        self._ref("call", callee, "chain", chain, text)

    def _jsx(self, name) -> None:
        chain = member_chain(name)
        if chain is None:
            return
        if len(chain) == 1 and not chain[0][:1].isupper():
            return  # <div>, <span>: HTML elements
        self._ref("call", name, "chain", chain, self.text(name))


def _unwrap_value(value):
    from esworkflow.graph.lang.typescript.extract import unwrap

    return unwrap(value)
