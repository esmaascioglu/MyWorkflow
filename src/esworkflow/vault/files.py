"""Vault paths and atomic writes. Standard library only (hooks write generated files)."""

from __future__ import annotations

import os
from pathlib import Path

VAULT = "vault"
SKIP_DIRS = ("_graph/", "_bench/")
SKIP_FILES = ("90-Sessions/handoff.md", "95-Memory/past-mistakes.md")


def vault_dir(ctx) -> Path:
    return ctx.brain / VAULT


def write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    tmp.write_bytes(text.encode("utf-8"))
    os.replace(tmp, path)


def vault_files(ctx) -> list[tuple[str, Path]]:
    """(vault-relative path, file) of every note that vault sync reads."""
    root = vault_dir(ctx)
    out: list[tuple[str, Path]] = []
    if not root.is_dir():
        return out
    for path in sorted(root.rglob("*.md")):
        rel = path.relative_to(root).as_posix()
        if any(part.startswith(".") for part in rel.split("/")):
            continue  # .obsidian and other hidden folders
        if rel.startswith(SKIP_DIRS) or rel in SKIP_FILES:
            continue
        out.append((rel, path))
    return out


def changed_files(ctx) -> list[str]:
    """Cheap mtime scan (no parsing, no yaml): files whose mtime differs from the last sync."""
    known = {r["path"]: r["mtime"] for r in ctx.conn.execute("SELECT path, mtime FROM docs")}
    return [rel for rel, path in vault_files(ctx) if known.get(rel) != path.stat().st_mtime]
