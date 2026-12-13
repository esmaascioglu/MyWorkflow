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


class UnknownLanguage(ValueError):
    pass


class Language(Protocol):
    name: str  # 'python', 'typescript', ...
    family: str  # languages of one family share one resolver and may import each other
    extensions: tuple[str, ...]  # with the dot, lowercase: ('.py',)
    install_hint: str | None  # the command that makes `available()` true, or None

    def available(self) -> bool: ...

    def module_id(self, rel_path: str, source_roots, scopes) -> str: ...

    def parse(self, source: bytes | str, rel_path: str, module_id: str) -> ParsedFile: ...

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


def family_resolver(family: str) -> Resolver:
    for language in REGISTRY.values():
        if language.family == family:
            return language.resolver()
    raise UnknownLanguage(f"no resolver for language family {family!r}")


def _register_builtin() -> None:
    from esworkflow.graph.lang.python import PythonLanguage

    register(PythonLanguage())


_register_builtin()
