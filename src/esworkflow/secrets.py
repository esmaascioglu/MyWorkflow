"""Secret patterns. Every tool that stores text rejects text that looks like a secret."""

from __future__ import annotations

import re
from collections.abc import Iterable

PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("private key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("AWS access key", re.compile(r"AKIA[0-9A-Z]{16}")),
    ("GitHub token", re.compile(r"gh[pousr]_[A-Za-z0-9]{36,}")),
    ("API key style", re.compile(r"sk-[A-Za-z0-9_-]{20,}")),
    (
        "assignment",
        re.compile(r"(?i)(api[_-]?key|secret|token|passw(or)?d)\s*[:=]\s*\S{8,}"),
    ),
]
_LONG = re.compile(r"[A-Za-z0-9+/_=-]{40,}")
_GIT_SHA = re.compile(r"[0-9a-f]{40}")


class SecretFound(ValueError):
    def __init__(self, pattern: str, field: str | None = None):
        self.pattern = pattern
        where = f" in {field}" if field else ""
        super().__init__(
            f"rejected: the text{where} looks like a secret ({pattern}). Remove it and try again."
        )


def find_secret(text: str, known: Iterable[str] = ()) -> str | None:
    """The name of the first matching pattern, or None.

    Node ids and file paths can be long, so the `known` strings are removed before the
    long-opaque-string test. A bare git commit sha (40 lowercase hex) is not a secret.
    """
    if not text:
        return None
    for name, pattern in PATTERNS:
        if pattern.search(text):
            return name
    stripped = text
    for item in sorted(set(known), key=len, reverse=True):
        if item:
            stripped = stripped.replace(item, " ")
    for match in _LONG.finditer(stripped):
        value = match.group(0)
        if _GIT_SHA.fullmatch(value):
            continue
        if any(c.isdigit() for c in value) and any(c.isalpha() for c in value):
            return "long opaque string"
    return None


def check(fields: dict[str, str | Iterable[str] | None], known: Iterable[str] = ()) -> None:
    """Raise SecretFound for the first field (a string or a list of strings) with a hit."""
    known = list(known)
    for field, value in fields.items():
        if value is None:
            continue
        values = [value] if isinstance(value, str) else list(value)
        for item in values:
            hit = find_secret(str(item), known)
            if hit:
                raise SecretFound(hit, field)
