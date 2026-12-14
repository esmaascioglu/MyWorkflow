"""Language registry: which language a file belongs to, and the adapter that parses it.

Every part of the tool asks `language_for(path)` instead of checking for `.py`. Standard library
only: the hooks import this module. An adapter imports its parser (for example tree-sitter) only
inside `parse`, so asking for a language costs nothing.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from esworkflow.graph.model import ParsedFile

# resolve(parsed, known_ids, *, lookup_module=None) -> Resolution
Resolver = Callable[..., object]

# Parse time limits per file for parsers that support one (tree-sitter).
HOOK_PARSE_LIMIT_MS = 150
INDEX_PARSE_LIMIT_MS = 2000


class UnknownLanguage(ValueError):
    pass


class Language(Protocol):
    name: str  # 'python', 'typescript', ...
    family: str  # languages of one family share one resolver and may import each other
    extensions: tuple[str, ...]  # with the dot, lowercase: ('.py',)
    install_hint: str | None  # the command that makes `available()` true, or None

    def available(self) -> bool: ...

    def module_id(self, rel_path: str, source_roots, scopes) -> str: ...

    def parse(
        self, source: bytes | str, rel_path: str, module_id: str, limit_ms: int | None = None
    ) -> ParsedFile: ...

    def resolver(self) -> Resolver: ...

    def is_test_file(self, path: str | None) -> bool: ...

    def is_test_node(self, node_id: str, kind: str, path: str | None) -> bool: ...


REGISTRY: dict[str, Language] = {}
_BY_EXTENSION: dict[str, Language] = {}


def register(language: Language) -> Language:
    REGISTRY[language.name] = language
    for ext in language.extensions:
        _BY_EXTENSION[ext] = language
    return language


def known_names() -> list[str]:
    return sorted(REGISTRY)


def extension_of(rel_path: str) -> str:
    return PurePosixPath(rel_path).suffix.lower()


def language_for(rel_path: str | None) -> Language | None:
    """The language of a file by its extension, enabled or not; None for other files."""
    if not rel_path:
        return None
    return _BY_EXTENSION.get(extension_of(rel_path))


def check_names(names) -> tuple[str, ...]:
    """The configured language names, validated. Raises UnknownLanguage."""
    out: list[str] = []
    for name in names:
        name = str(name).strip().lower()
        if name not in REGISTRY:
            raise UnknownLanguage(
                f"unknown language {name!r} in [project] languages; "
                f"known languages: {', '.join(known_names())}"
            )
        if name not in out:
            out.append(name)
    return tuple(out)


def enabled(ctx) -> list[Language]:
    """The languages the project's config enables (default: Python only)."""
    return [REGISTRY[name] for name in ctx.config.languages if name in REGISTRY]


def enabled_language_for(ctx, rel_path: str | None) -> Language | None:
    """The file's language when the config enables it, else None (path rules only)."""
    language = language_for(rel_path)
    if language is None or language.name not in ctx.config.languages:
        return None
    return language


def is_test_file(path: str | None) -> bool:
    language = language_for(path)
    return bool(language and language.is_test_file(path))


def is_test_node(node_id: str, kind: str, path: str | None) -> bool:
    language = language_for(path)
    return bool(language and language.is_test_node(node_id, kind, path))


def group_by_family(parsed: list[ParsedFile]) -> Mapping[str, list[ParsedFile]]:
    """Parsed files grouped by language family, in first-seen order."""
    groups: dict[str, list[ParsedFile]] = {}
    for pf in parsed:
        language = REGISTRY.get(pf.language)
        family = language.family if language else pf.language
        groups.setdefault(family, []).append(pf)
    return groups


def family_of(language_name: str) -> str:
    language = REGISTRY.get(language_name)
    return language.family if language else language_name


# ---- module id collisions -------------------------------------------------------------------

# Among non-Python files with one module id, the first in this order keeps it (then path order).
COLLISION_ORDER = (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs")

# Start of `ParsedFile.error` when the file's parser could not be loaded (the extra is missing).
PARSER_UNAVAILABLE = "ParserUnavailable:"


def _is_python(rel_path: str) -> bool:
    language = language_for(rel_path)
    return language is not None and language.name == "python"


def _collision_rank(rel_path: str) -> tuple[int, str]:
    ext = extension_of(rel_path)
    rank = COLLISION_ORDER.index(ext) if ext in COLLISION_ORDER else len(COLLISION_ORDER)
    return rank, rel_path


def _prefixes(mid: str) -> list[str]:
    """`a.b.c` -> `a`, `a.b`, `a.b.c`."""
    parts = mid.split(".")
    return [".".join(parts[:i]) for i in range(1, len(parts) + 1)]


def assign_module_ids(base_ids: Mapping[str, str]) -> dict[str, str]:
    """Final module ids from each file's own id (`path -> base id`), so that ids of different
    files never collide.

    Python ids never change. A non-Python module keeps its base id unless that id is taken:
    it equals or overlaps the dotted namespace of a Python module, or of a non-Python module
    earlier in `COLLISION_ORDER` and path order. Overlap means one id is a dotted prefix of the
    other (`src.models` and `src.models.User`), so a child id of one could equal the other's
    id. A taken id gets `~<extension>` on its last segment (`report~ts`, `src.money~js`), then
    `~<extension>2`, `3`, ... Node names never contain `~`, so a suffixed id equals no child
    id, and its children inherit it, so the dotted-prefix rule still holds.
    """
    out = {path: mid for path, mid in base_ids.items() if _is_python(path)}
    ids = set(out.values())  # every id given so far
    prefixes = {p for mid in ids for p in _prefixes(mid)}  # ...and all their dotted prefixes

    def overlaps(mid: str) -> bool:
        # equal to a given id or a dotted prefix of one, or one of them is a prefix of `mid`
        return mid in prefixes or any(p in ids for p in _prefixes(mid)[:-1])

    for path in sorted((p for p in base_ids if p not in out), key=_collision_rank):
        base = mid = base_ids[path]
        if overlaps(base):
            ext = extension_of(path).lstrip(".") or "x"
            mid, n = f"{base}~{ext}", 2
            # The suffix settles the prefix side; only an equal or longer id can still clash.
            while mid in prefixes:
                mid, n = f"{base}~{ext}{n}", n + 1
        ids.add(mid)
        prefixes.update(_prefixes(mid))
        out[path] = mid
    return out


def family_resolver(family: str) -> Resolver:
    for language in REGISTRY.values():
        if language.family == family:
            return language.resolver()
    raise UnknownLanguage(f"no resolver for language family {family!r}")


def _register_builtin() -> None:
    from esworkflow.graph.lang.python import PythonLanguage
    from esworkflow.graph.lang.typescript import JavaScriptLanguage, TypeScriptLanguage

    register(PythonLanguage())
    register(TypeScriptLanguage())
    register(JavaScriptLanguage())


_register_builtin()
