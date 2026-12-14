"""Tree-sitter, loaded lazily: the only module that imports `tree_sitter` and the grammars.

`tree_sitter` and the grammar modules come from the optional extra `esworkflow[typescript]`.
They are imported inside the functions below, on first use, so importing this module costs
nothing and a Python-only install never loads them.

Parsing has a time limit: the source is handed to `Parser.parse` through its read callback,
because the progress callback is ignored when the source is passed as bytes (py-tree-sitter
0.27.0). A parse the callback stops raises `ValueError("Parsing failed")`, turned into
`ParseTimeout` here.
"""

from __future__ import annotations

import time
from importlib.util import find_spec  # checks that our own optional extra is installed
from pathlib import Path

QUERIES = Path(__file__).parent  # <language>/queries/<name>.scm below this folder
_CHUNK = 64 * 1024

# grammar name -> (module, function that returns the language pointer)
GRAMMARS = {
    "typescript": ("tree_sitter_typescript", "language_typescript"),
    "tsx": ("tree_sitter_typescript", "language_tsx"),
    "javascript": ("tree_sitter_javascript", "language"),
}

_languages: dict[str, object] = {}
_parsers: dict[str, object] = {}
_queries: dict[tuple[str, str, str], object] = {}
_available: dict[str, bool] = {}


class GrammarUnavailable(RuntimeError):
    """The optional extra that provides tree-sitter or the grammar is not installed."""


class ParseTimeout(RuntimeError):
    def __init__(self, limit_ms: int):
        self.limit_ms = limit_ms
        super().__init__(f"ParseTimeout: {limit_ms} ms")


def available(grammar: str) -> bool:
    """True when tree-sitter and the grammar's package are installed. Imports nothing."""
    if grammar not in _available:
        module = GRAMMARS.get(grammar, ("",))[0]
        try:
            ok = bool(module) and all(find_spec(m) is not None for m in ("tree_sitter", module))
        except (ImportError, ValueError):
            ok = False
        _available[grammar] = ok
    return _available[grammar]


def load(grammar: str):
    """The tree-sitter `Language` of a grammar, imported and cached on first use."""
    if grammar in _languages:
        return _languages[grammar]
    if grammar not in GRAMMARS:
        raise GrammarUnavailable(f"unknown grammar {grammar!r}")
    module_name, function = GRAMMARS[grammar]
    try:
        import tree_sitter

        if module_name == "tree_sitter_typescript":
            import tree_sitter_typescript as module
        else:
            import tree_sitter_javascript as module
        language = tree_sitter.Language(getattr(module, function)())
    except ImportError as exc:
        raise GrammarUnavailable(f"{module_name} is not installed: {exc}") from exc
    _languages[grammar] = language
    return language


def _parser(grammar: str):
    if grammar not in _parsers:
        import tree_sitter

        _parsers[grammar] = tree_sitter.Parser(load(grammar))
    return _parsers[grammar]


def parse(grammar: str, data: bytes, limit_ms: int):
    """Parse `data` (UTF-8 bytes). Raises ParseTimeout when the parse takes longer than
    `limit_ms`, GrammarUnavailable without the extra."""
    parser = _parser(grammar)
    view = memoryview(data)
    start = time.perf_counter()
    deadline = start + limit_ms / 1000

    def read(offset: int, _point) -> bytes:
        return bytes(view[offset : offset + _CHUNK])

    def progress(_offset: int, _has_error: bool) -> bool:
        return time.perf_counter() > deadline  # True stops the parse

    try:
        tree = parser.parse(read, progress_callback=progress)
    except ValueError as exc:  # "Parsing failed": the progress callback stopped it
        parser.reset()  # a stopped parse is otherwise resumed by the next call
        raise ParseTimeout(limit_ms) from exc
    if tree is None:
        parser.reset()
        raise ParseTimeout(limit_ms)
    return tree


def query_text(text: str, grammar: str) -> str:
    """The query text for one grammar. A block between `; only: <grammar> ...` and
    `; end only` is kept only for the grammars it names, so one file can serve grammars whose
    node types differ (TypeScript has `interface_declaration`, JavaScript does not)."""
    out: list[str] = []
    keep = True
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("; only:"):
            keep = grammar in stripped.removeprefix("; only:").split()
            continue
        if stripped == "; end only":
            keep = True
            continue
        if keep:
            out.append(line)
    return "\n".join(out) + "\n"


def query(grammar: str, language_folder: str, name: str):
    """The compiled query `<language_folder>/queries/<name>.scm` for a grammar, cached. A
    broken query file raises `tree_sitter.QueryError`. `a+b` compiles the files `a.scm` and
    `b.scm` into one query: each compile has a fixed cost of a few ms, which a hook pays once
    per grammar this way (sprint 5 step 11). Capture names must then be distinct."""
    key = (grammar, language_folder, name)
    if key not in _queries:
        import tree_sitter

        texts = []
        for part in name.split("+"):
            path = QUERIES / language_folder / "queries" / f"{part}.scm"
            texts.append(query_text(path.read_text(encoding="utf-8"), grammar))
        _queries[key] = tree_sitter.Query(load(grammar), "\n".join(texts))
    return _queries[key]


def captures(compiled_query, node) -> dict[str, list]:
    """capture name -> captured nodes, in document order."""
    import tree_sitter

    found = tree_sitter.QueryCursor(compiled_query).captures(node)
    return {name: sorted(nodes, key=lambda n: n.start_byte) for name, nodes in found.items()}


def matches(compiled_query, node) -> list[tuple[int, dict[str, list]]]:
    """(pattern index, capture name -> nodes) per match, in document order."""
    import tree_sitter

    return tree_sitter.QueryCursor(compiled_query).matches(node)


def clear_caches() -> None:
    """Forget loaded languages, parsers and queries (tests)."""
    _languages.clear()
    _parsers.clear()
    _queries.clear()
    _available.clear()
