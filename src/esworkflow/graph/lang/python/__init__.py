"""The Python adapter: the standard library `ast` builder and the sprint 1 resolver.

Standard library only, and light: `builder` and `resolve` are imported only when a file is parsed
or resolved, so the hooks can ask about languages without loading them.
"""

from __future__ import annotations

import re
from pathlib import Path, PurePosixPath

_TEST_FILE = re.compile(r"(^|/)(test_[^/]*|[^/]*_test)\.py$")


class PythonLanguage:
    name = "python"
    family = "python"
    extensions = (".py",)
    install_hint = None

    def available(self) -> bool:
        return True

    def module_id(self, rel_path: str, source_roots, scopes) -> str:
        from esworkflow.graph.lang.python.builder import module_id_for

        return module_id_for(rel_path, source_roots, scopes)

    def parse(self, source: bytes | str, rel_path: str, module_id: str, limit_ms=None):
        """Parse bytes (decoded by PEP 263 rules) or text. A file that cannot be decoded or
        parsed gives a ParsedFile with `error` set and no nodes. `ast` has no time limit, so
        `limit_ms` is ignored."""
        from esworkflow.graph.lang.python.builder import decode_source, parse_source
        from esworkflow.graph.model import ParsedFile

        if isinstance(source, bytes):
            try:
                source = decode_source(source)
            except (SyntaxError, UnicodeDecodeError, LookupError) as exc:
                return ParsedFile(rel_path, module_id, [], [], f"{type(exc).__name__}: {exc}")
        return parse_source(source, rel_path, module_id)

    def resolver(self):
        from esworkflow.graph.lang.python.resolve import resolve_full

        return resolve_full

    def is_test_file(self, path: str | None) -> bool:
        return bool(path) and bool(_TEST_FILE.search(path))

    def is_test_node(self, node_id: str, kind: str, path: str | None) -> bool:
        if kind not in ("function", "method") or not path:
            return False
        return node_id.rsplit(".", 1)[-1].startswith("test_") and self.is_test_file(path)

    # ---- Python only ----------------------------------------------------------------------

    def has_source_packages(self, folder: Path) -> bool:
        """True when `folder` holds a package or a module (for `<scope>/src` source roots)."""
        if not folder.is_dir():
            return False
        for child in folder.iterdir():
            if child.is_dir() and (child / "__init__.py").is_file():
                return True
            if child.is_file() and child.suffix == ".py":
                return True
        return False

    def is_package_init(self, path: str) -> bool:
        return PurePosixPath(path).name == "__init__.py"
