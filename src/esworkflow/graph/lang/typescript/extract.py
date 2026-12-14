"""Pass 1 for TypeScript and JavaScript: definitions, containment, bindings, raw references.

The file is parsed with tree-sitter (`lang.treesitter`, with a time limit) and read with the
query files in `queries/`. Nothing of the indexed repository is executed.

Node rules (sprint 5, section 6): functions with a body at any depth; `const` arrow functions and
function expressions at module level or directly in a function body, seen through parentheses,
`as`, `satisfies`, `!` and type assertions; classes, abstract classes and class expressions bound
to a `const`; methods, getters, setters, constructors, `#private` methods and arrow functions in
class properties; interfaces and enums (kind `class`); `export default` functions and classes
without a name (`<module>.default`). Not nodes: declarations without a body, `declare`
statements, type aliases, object-literal methods, `namespace` blocks.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from esworkflow.graph.lang import PARSER_UNAVAILABLE, treesitter
from esworkflow.graph.model import Node, ParsedFile, content_hash

FOLDER = "typescript"
# One compiled query per grammar for both files (capture names are distinct).
QUERY = "definitions+references"
_LINE = re.compile(r"[^\n]*\n|[^\n]+$")


def split_lines(text: str) -> list[str]:
    """Lines with their endings, split on \\n only: tree-sitter counts rows by \\n, so a
    lone \\r stays inside its line (and \\r\\n ends one line)."""
    return _LINE.findall(text)


_WRAPPERS = (
    "parenthesized_expression",
    "as_expression",
    "satisfies_expression",
    "non_null_expression",
    "type_assertion",
)
_FUNCTION_VALUES = ("arrow_function", "function_expression")
_FUNCTION_LIKE = (
    "function_declaration",
    "generator_function_declaration",
    "function_expression",
    "generator_function",
    "arrow_function",
    "method_definition",
)
_CLASS_LIKE = ("class_declaration", "abstract_class_declaration", "class")


@dataclass
class _Def:
    tree_node: object  # the tree-sitter node whose range gives containment
    outer: object  # the node whose range gives the node's lines (with `export`, decorators)
    name: str
    kind: str
    source_kind: str
    value: object = None  # the function or class of a `const` or a class property

    @property
    def body(self):
        """The function or class itself: its own scope, `this` and `extends` belong to it."""
        return self.value if self.value is not None else self.tree_node


def _first_error_line(root) -> int:
    """Line (1-based) of the first ERROR or MISSING node."""
    cursor = root.walk()
    while True:
        node = cursor.node
        if node.is_error or node.is_missing:
            return node.start_point[0] + 1
        if node.has_error and cursor.goto_first_child():
            continue
        while not cursor.goto_next_sibling():
            if not cursor.goto_parent():
                return root.start_point[0] + 1


# Type-only constructs: a parse error inside one of them touches no node and no edge, because
# definitions and references are never read from type positions.
_TYPE_ONLY = (
    "type_alias_declaration",
    "interface_declaration",
    "type_annotation",
    "type_arguments",
    "type_parameters",
    "ambient_declaration",
)


def _error_nodes(root):
    """Every ERROR and MISSING node (outermost ones; their insides are not entered)."""
    out = []
    stack = [root]
    while stack:
        node = stack.pop()
        if node.is_error or node.is_missing:
            out.append(node)
            continue
        if node.has_error:
            stack.extend(node.children)
    return out


def errors_only_in_types(root) -> bool:
    """True when every parse error lies inside a type-only construct. The TypeScript grammar
    rejects some valid types (a generic call signature on the line after another member of an
    object type), and tree-sitter keeps such an error inside the type."""
    for node in _error_nodes(root):
        parent = node.parent
        while parent is not None and parent.type not in _TYPE_ONLY:
            parent = parent.parent
        if parent is None:
            return False
    return True


def unwrap(value):
    """The expression inside parentheses, `as`, `satisfies`, `!` and type assertions."""
    while value is not None and value.type in _WRAPPERS:
        inner = [c for c in value.named_children if c.type not in ("type_arguments",)]
        if value.type in ("as_expression", "satisfies_expression"):
            inner = inner[:1]  # the expression; the type comes after it
        elif value.type == "type_assertion":
            inner = inner[-1:]  # <T>expr: the expression comes last
        value = inner[0] if inner else None
    return value


def _outside_anonymous_functions(defs: list[_Def]) -> list[_Def]:
    """Definitions inside an anonymous function (a callback: `it('...', () => { function
    Counter() {} })`) are left out: the callback has no id, so they would all be named after
    the module and collide. Their calls belong to the node around the callback, like the rest of
    the callback's code."""
    kept = defs
    while True:  # a definition inside a left-out one is left out too
        bodies = {d.body.id for d in kept}
        inner = []
        for d in kept:
            parent = d.tree_node.parent
            while parent is not None and parent.type not in _FUNCTION_LIKE:
                parent = parent.parent
            if parent is None or parent.id in bodies:
                inner.append(d)
        if len(inner) == len(kept):
            return kept
        kept = inner


def _inside_declare(node) -> bool:
    parent = node.parent
    while parent is not None:
        if parent.type == "ambient_declaration":
            return True
        parent = parent.parent
    return False


def _function_body_owner(block):
    """The function whose body is `block`, or None."""
    parent = block.parent
    if parent is not None and parent.type in _FUNCTION_LIKE:
        if parent.child_by_field_name("body") == block:
            return parent
    return None


def _with_export(node):
    parent = node.parent
    return parent if parent is not None and parent.type == "export_statement" else node


def _start_line(outer) -> int:
    """First line of a definition: its first decorator or its `export` keyword."""
    start = outer.start_point[0]
    sibling = outer.prev_named_sibling
    while sibling is not None and sibling.type == "decorator":  # class member decorators
        start = sibling.start_point[0]
        sibling = sibling.prev_named_sibling
    for child in outer.named_children:
        if child.type == "decorator":
            start = min(start, child.start_point[0])
    return start + 1


def _end_line(node) -> int:
    row, col = node.end_point
    if col == 0 and row > node.start_point[0]:
        return row  # ends at the start of the next line
    return row + 1


def doc_text(comment_text: str) -> str | None:
    """The first non-empty line of a `/** ... */` comment, without `*` and `@tag` lines."""
    if not comment_text.startswith("/**") or comment_text.startswith("/**/"):
        return None
    body = comment_text[3:]
    body = body[:-2] if body.endswith("*/") else body
    for line in body.splitlines():
        line = line.strip().lstrip("*").strip()
        if not line or line.startswith("@"):
            continue
        return line
    return None


def _doc_above(outer, start_line: int) -> tuple[str | None, object | None]:
    """The doc of the JSDoc comment that ends on the line above the definition."""
    sibling = outer.prev_named_sibling
    while sibling is not None and sibling.type == "decorator":
        sibling = sibling.prev_named_sibling
    if sibling is None or sibling.type != "comment":
        return None, None
    if sibling.end_point[0] + 1 != start_line - 1:
        return None, None
    return doc_text(sibling.text.decode("utf-8", "replace")), sibling


class _Extractor:
    def __init__(self, data: bytes, rel_path: str, module_id: str, grammar: str, language: str):
        self.data = data
        self.text = data.decode("utf-8", "replace")
        self.lines = split_lines(self.text)
        self.path = rel_path
        self.module_id = module_id
        self.grammar = grammar
        self.language = language
        self.collisions = 0

    def node_text(self, node) -> str:
        return node.text.decode("utf-8", "replace") if node is not None else ""

    # ---- definitions ---------------------------------------------------------------------

    def candidates(self, root) -> list[_Def]:
        query = treesitter.query(self.grammar, FOLDER, QUERY)
        found: list[_Def] = []
        for _pattern, caps in treesitter.matches(query, root):
            label = next((k for k in caps if k.startswith("definition.")), None)
            if label is None:
                continue  # a pattern of references.scm (one compiled query holds both)
            node = caps[label][0]
            name_node = (caps.get("name") or [None])[0]
            value = (caps.get("value") or [None])[0]
            item = self._candidate(label.removeprefix("definition."), node, name_node, value)
            if item is not None and not _inside_declare(node):
                found.append(item)
        return _outside_anonymous_functions(found)

    def _candidate(self, label: str, node, name_node, value) -> _Def | None:
        name = self.node_text(name_node)
        if label == "function":
            return _Def(node, _with_export(node), name, "function", "function")
        if label in ("class", "interface", "enum"):
            return _Def(node, _with_export(node), name, "class", label)
        if label == "method":
            return _Def(node, node, name, "method", "method")
        if label == "field":
            if unwrap(value) is None or unwrap(value).type not in _FUNCTION_VALUES:
                return None
            return _Def(node, node, name, "method", "method", unwrap(value))
        if label == "variable":
            return self._const(node, name, unwrap(value))
        if label == "default":
            kind = "class" if value.type == "class" else "function"
            source = {"class": "class", "arrow_function": "arrow"}.get(value.type, "function")
            if value.type == "class" and value.child_by_field_name("name") is not None:
                name = self.node_text(value.child_by_field_name("name"))
            else:
                name = "default"
            return _Def(value, node, name, kind, source)
        return None

    def _const(self, declarator, name: str, value) -> _Def | None:
        if value is None or value.type not in (*_FUNCTION_VALUES, "class"):
            return None
        declaration = declarator.parent
        if declaration is None or declaration.type != "lexical_declaration":
            return None
        if self.node_text(declaration.child(0)) != "const":
            return None
        holder = _with_export(declaration).parent
        if holder is None:
            return None
        if holder.type != "program" and not (
            holder.type == "statement_block" and _function_body_owner(holder) is not None
        ):
            return None  # only at module level or directly in a function body
        single = len([c for c in declaration.named_children if c.type == "variable_declarator"])
        outer = _with_export(declaration) if single == 1 else declarator
        if value.type == "class":
            return _Def(declarator, outer, name, "class", "class", value)
        return _Def(declarator, outer, name, "function", "arrow", value)

    def build_nodes(self, defs: list[_Def]) -> tuple[list[Node], list[tuple[_Def, str]]]:
        """Nodes with ids from containment (innermost enclosing definition by range), and every
        definition with its node id."""
        defs = sorted(defs, key=lambda d: (d.tree_node.start_byte, -d.tree_node.end_byte))
        nodes: dict[str, Node] = {}
        stack: list[tuple[_Def, str]] = []
        placed: list[tuple[_Def, str]] = []
        for d in defs:
            while stack and stack[-1][0].tree_node.end_byte <= d.tree_node.start_byte:
                stack.pop()
            parent_id = stack[-1][1] if stack else self.module_id
            kind = d.kind
            node_id = f"{parent_id}.{d.name}"
            start = _start_line(d.outer)
            end = max(start, _end_line(d.outer))
            text = "".join(self.lines[start - 1 : end])
            doc, _ = _doc_above(d.outer, start)
            node = Node(
                id=node_id,
                kind=kind,
                path=self.path,
                start_line=start,
                end_line=end,
                text=text,
                doc=doc,
                content_hash=content_hash(text),
                parent=parent_id,
                source_kind=d.source_kind,
            )
            if node_id in nodes:
                self.collisions += 1
                del nodes[node_id]
            nodes[node_id] = node
            placed.append((d, node_id))
            stack.append((d, node_id))
        return list(nodes.values()), placed

    def module_node(self, root, nodes: list[Node]) -> Node:
        covered: set[int] = set()
        starts = {n.start_line for n in nodes}
        for n in nodes:
            if n.parent == self.module_id:
                covered.update(range(n.start_line, n.end_line + 1))
        text = "".join(
            line
            for number, line in enumerate(self.lines, start=1)
            if number not in covered and line.strip()
        )
        doc = None
        for child in root.named_children:
            if child.type != "comment":
                break
            comment_doc = doc_text(self.node_text(child))
            if comment_doc is not None and child.end_point[0] + 2 not in starts:
                doc = comment_doc
                break
        return Node(
            id=self.module_id,
            kind="module",
            path=self.path,
            start_line=1,
            end_line=max(1, len(self.lines)),
            text=text,
            doc=doc,
            content_hash=content_hash(text),
        )

    def run(self, root) -> ParsedFile:
        from esworkflow.graph.lang.typescript.references import Collector

        nodes, placed = self.build_nodes(self.candidates(root))
        module = self.module_node(root, nodes)
        refs = Collector(self, root, placed)
        refs.run()
        return ParsedFile(
            path=self.path,
            module_id=self.module_id,
            nodes=[module, *nodes],
            raw_refs=refs.refs,
            error=None,
            bindings=refs.bindings,
            collisions=self.collisions,
            language=self.language,
        )


def parse_file(
    data: bytes, rel_path: str, module_id: str, *, grammar: str, language: str, limit_ms: int
) -> ParsedFile:
    data = data.removeprefix(b"\xef\xbb\xbf")
    try:
        tree = treesitter.parse(grammar, data, limit_ms)
    except treesitter.ParseTimeout as exc:
        return ParsedFile(rel_path, module_id, [], [], str(exc), language=language)
    except treesitter.GrammarUnavailable as exc:  # the extra was removed after indexing
        error = f"{PARSER_UNAVAILABLE} {exc}"
        return ParsedFile(rel_path, module_id, [], [], error, language=language)
    root = tree.root_node
    if root.has_error and not errors_only_in_types(root):
        error = f"SyntaxError: line {_first_error_line(root)}"
        return ParsedFile(rel_path, module_id, [], [], error, language=language)
    return _Extractor(data, rel_path, module_id, grammar, language).run(root)
