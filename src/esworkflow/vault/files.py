"""Vault paths and atomic writes. Standard library only (hooks write generated files)."""

from __future__ import annotations

import os
from pathlib import Path

VAULT = "vault"


def vault_dir(ctx) -> Path:
    return ctx.brain / VAULT


def write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    tmp.write_bytes(text.encode("utf-8"))
    os.replace(tmp, path)
