"""Which files belong to the index. Light on purpose: the pre-edit hook imports it."""

from __future__ import annotations

from esworkflow import globs


def in_scope(ctx, rel_path: str) -> bool:
    if not rel_path.endswith(".py"):
        return False
    if globs.match_any(rel_path, ctx.config.exclude):
        return False
    for scope in ctx.config.scope:
        if scope == "." or rel_path == scope or rel_path.startswith(scope.rstrip("/") + "/"):
            return True
    return False
