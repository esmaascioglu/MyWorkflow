"""Which files belong to the index. Light on purpose: the pre-edit hook imports it."""

from __future__ import annotations

from esworkflow import globs
from esworkflow.graph.lang import enabled_language_for


def path_in_scope(ctx, rel_path: str) -> bool:
    """Under a scope folder and not excluded, whatever the file's language."""
    if globs.match_any(rel_path, ctx.config.exclude):
        return False
    for scope in ctx.config.scope:
        if scope == "." or rel_path == scope or rel_path.startswith(scope.rstrip("/") + "/"):
            return True
    return False


def in_scope(ctx, rel_path: str) -> bool:
    """True for a file of an enabled language whose parser is installed, under a scope folder
    and not excluded. Any other file keeps the path rules only."""
    language = enabled_language_for(ctx, rel_path)
    if language is None or not path_in_scope(ctx, rel_path):
        return False
    return language.available()
