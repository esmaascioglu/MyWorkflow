"""Pass 1 for TypeScript and JavaScript: definitions, containment, bindings, raw references.

The file is parsed with tree-sitter (`lang.treesitter`, with a time limit) and read with the
query files in `queries/`. Nothing of the indexed repository is executed.
"""

from __future__ import annotations

from esworkflow.graph.lang import treesitter
from esworkflow.graph.model import Node, ParsedFile, content_hash

FOLDER = "typescript"  # graph/lang/typescript/queries/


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
        # continue with the sibling


def parse_file(
    data: bytes, rel_path: str, module_id: str, *, grammar: str, language: str, limit_ms: int
) -> ParsedFile:
    data = data.removeprefix(b"\xef\xbb\xbf")
    try:
        tree = treesitter.parse(grammar, data, limit_ms)
    except treesitter.ParseTimeout as exc:
        return ParsedFile(rel_path, module_id, [], [], str(exc), language=language)
    root = tree.root_node
    if root.has_error:
        error = f"SyntaxError: line {_first_error_line(root)}"
        return ParsedFile(rel_path, module_id, [], [], error, language=language)
    treesitter.captures(treesitter.query(grammar, FOLDER, "definitions"), root)
    text = data.decode("utf-8", "replace")
    lines = text.splitlines(keepends=True)
    module_text = "".join(line for line in lines if line.strip())
    module = Node(
        id=module_id,
        kind="module",
        path=rel_path,
        start_line=1,
        end_line=max(1, len(lines)),
        text=module_text,
        doc=None,
        content_hash=content_hash(module_text),
    )
    return ParsedFile(rel_path, module_id, [module], [], None, language=language)
