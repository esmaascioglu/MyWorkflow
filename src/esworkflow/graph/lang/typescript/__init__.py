"""The TypeScript and JavaScript adapters: one language family, parsed with tree-sitter.

Standard library only. The grammars come from the optional extra `esworkflow[typescript]`;
`extract` and `resolve` (and through them `tree_sitter`) are imported only when a file is parsed
or resolved.
"""

from __future__ import annotations

import re
from pathlib import PurePosixPath

FAMILY = "typescript"
INSTALL_HINT = (
    "uv tool install --force 'esworkflow[typescript]' "
    "(from a checkout: uv tool install --force '.[typescript]')"
)

_TEST_FILE = re.compile(r"(^|/)(__tests__/.*|[^/]*\.(test|spec)\.[^/]+)$")


def ts_module_id(rel_path: str, source_roots, scopes) -> str:
    """Module id of a TypeScript or JavaScript file: the path relative to the first matching
    source root (else the scope folder that holds it, else the repository root), without the
    language extension, `/` replaced by `.`, and every dot left inside a path segment replaced
    by `_` (`tests/basic.test.tsx` -> `tests.basic_test`). `index` stays a segment."""
    path = PurePosixPath(rel_path)

    def relative_to(root: str) -> PurePosixPath | None:
        if root in (".", ""):
            return path
        try:
            return path.relative_to(root)
        except ValueError:
            return None

    rel = None
    for root in [*source_roots, *scopes]:
        rel = relative_to(root)
        if rel is not None:
            break
    if rel is None:
        rel = path
    parts = list(rel.parts)
    name = parts[-1]
    suffix = PurePosixPath(name).suffix
    parts[-1] = name[: -len(suffix)] if suffix else name
    return ".".join(part.replace(".", "_") for part in parts if part)


class _TreeSitterLanguage:
    family = FAMILY
    install_hint = INSTALL_HINT
    name = ""
    extensions: tuple[str, ...] = ()

    def grammar_for(self, rel_path: str) -> str:
        raise NotImplementedError

    def grammars(self) -> tuple[str, ...]:
        raise NotImplementedError

    def available(self) -> bool:
        from esworkflow.graph.lang import treesitter

        return all(treesitter.available(g) for g in self.grammars())

    def module_id(self, rel_path: str, source_roots, scopes) -> str:
        return ts_module_id(rel_path, source_roots, scopes)

    def parse(self, source: bytes | str, rel_path: str, module_id: str, limit_ms=None):
        from esworkflow.graph.lang import INDEX_PARSE_LIMIT_MS
        from esworkflow.graph.lang.typescript.extract import parse_file

        data = source.encode("utf-8") if isinstance(source, str) else source
        return parse_file(
            data,
            rel_path,
            module_id,
            grammar=self.grammar_for(rel_path),
            language=self.name,
            limit_ms=INDEX_PARSE_LIMIT_MS if limit_ms is None else int(limit_ms),
        )

    def resolver(self):
        from esworkflow.graph.lang.typescript.resolve import resolve_full

        return resolve_full

    def is_test_file(self, path: str | None) -> bool:
        return bool(path) and bool(_TEST_FILE.search(path))

    def is_test_node(self, node_id: str, kind: str, path: str | None) -> bool:
        """In a test file the module node and every function count as test nodes."""
        return kind in ("module", "function", "method") and self.is_test_file(path)


class TypeScriptLanguage(_TreeSitterLanguage):
    name = "typescript"
    extensions = (".ts", ".tsx", ".mts", ".cts")

    def grammar_for(self, rel_path: str) -> str:
        return "tsx" if rel_path.lower().endswith(".tsx") else "typescript"

    def grammars(self) -> tuple[str, ...]:
        return ("typescript", "tsx")


class JavaScriptLanguage(_TreeSitterLanguage):
    name = "javascript"
    extensions = (".js", ".jsx", ".mjs", ".cjs")

    def grammar_for(self, rel_path: str) -> str:
        return "javascript"  # the JavaScript grammar parses JSX

    def grammars(self) -> tuple[str, ...]:
        return ("javascript",)
