"""Vectors in the brain's SQLite file, with the `sqlite-vec` extension.

Only code that needs vectors loads the extension; hooks never do. A Python build without
loadable SQLite extensions raises `VectorsUnavailable` once; keyword search keeps working.
Checked against sqlite-vec 0.1.9: partition keys, metadata filters with `=` and `IN`, `DELETE`;
`INSERT OR REPLACE` is not supported, so an upsert deletes first.
"""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path

UNAVAILABLE_MESSAGE = (
    "vector search is off: this Python cannot load SQLite extensions. Keyword search still "
    "works. The fix is a Python build with loadable extension support, for example one "
    "installed by `uv python install` or by Homebrew."
)


class VectorsUnavailable(RuntimeError):
    def __init__(self, detail: str = ""):
        super().__init__(UNAVAILABLE_MESSAGE + (f" ({detail})" if detail else ""))


def _load(conn: sqlite3.Connection) -> None:
    import sqlite_vec

    conn.enable_load_extension(True)
    try:
        sqlite_vec.load(conn)
    finally:
        conn.enable_load_extension(False)


def enable(conn: sqlite3.Connection) -> None:
    """Load sqlite-vec into an open connection (idempotent)."""
    try:
        conn.execute("SELECT vec_version()").fetchone()
        return
    except sqlite3.OperationalError:
        pass
    try:
        _load(conn)
    except (
        AttributeError,
        sqlite3.OperationalError,
        sqlite3.NotSupportedError,
        ImportError,
    ) as exc:
        raise VectorsUnavailable(f"{type(exc).__name__}: {exc}") from exc


def available() -> tuple[bool, str]:
    """(True, version) or (False, the reason)."""
    conn = sqlite3.connect(":memory:")
    try:
        enable(conn)
        return True, conn.execute("SELECT vec_version()").fetchone()[0]
    except VectorsUnavailable as exc:
        return False, str(exc)
    finally:
        conn.close()


def connect_with_vectors(path: Path) -> sqlite3.Connection:
    from esworkflow import db

    conn = db.connect(path)
    enable(conn)
    return conn


def slug(model_key: str) -> str:
    return re.sub(r"[^a-z0-9]", "_", model_key.lower())


def table_name(model_key: str, prefix: str = "vec") -> str:
    return f"{prefix}_{slug(model_key)}"


def serialize(vector: list[float]) -> bytes:
    import sqlite_vec

    return sqlite_vec.serialize_float32(vector)


def ensure_table(conn: sqlite3.Connection, model_key: str, dim: int, prefix: str = "vec") -> str:
    enable(conn)
    table = table_name(model_key, prefix)
    conn.execute(
        f"CREATE VIRTUAL TABLE IF NOT EXISTS {table} USING vec0("
        f"chunk_id INTEGER PRIMARY KEY, embedding float[{int(dim)}], "
        f"kind TEXT PARTITION KEY, branch TEXT, top_dir TEXT)"
    )
    return table


def table_exists(conn: sqlite3.Connection, table: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
    ).fetchone()
    return row is not None


def upsert(
    conn, table: str, chunk_id: int, vector: list[float], kind: str, branch: str, top_dir: str
) -> None:
    conn.execute(f"DELETE FROM {table} WHERE chunk_id = ?", (chunk_id,))
    conn.execute(
        f"INSERT INTO {table}(chunk_id, embedding, kind, branch, top_dir) VALUES (?, ?, ?, ?, ?)",
        (chunk_id, serialize(vector), kind, branch or "", top_dir or ""),
    )


def delete(conn, table: str, chunk_ids: list[int]) -> None:
    for i in range(0, len(chunk_ids), 500):
        part = chunk_ids[i : i + 500]
        marks = ",".join("?" * len(part))
        conn.execute(f"DELETE FROM {table} WHERE chunk_id IN ({marks})", part)


def knn(
    conn,
    table: str,
    query_vector: list[float],
    k: int,
    kind: str | None,
    branches: list[str] | None,
) -> list[tuple[int, float]]:
    """Nearest chunks: [(chunk_id, L2 distance)], closest first."""
    sql = f"SELECT chunk_id, distance FROM {table} WHERE embedding MATCH ? AND k = ?"
    params: list = [serialize(query_vector), int(k)]
    if kind:
        sql += " AND kind = ?"
        params.append(kind)
    if branches:
        sql += f" AND branch IN ({','.join('?' * len(branches))})"
        params += list(branches)
    sql += " ORDER BY distance"
    return [(int(r[0]), float(r[1])) for r in conn.execute(sql, params).fetchall()]


def get_vector(conn, table: str, chunk_id: int) -> list[float] | None:
    import struct

    row = conn.execute(f"SELECT embedding FROM {table} WHERE chunk_id = ?", (chunk_id,)).fetchone()
    if row is None:
        return None
    blob = row[0]
    return list(struct.unpack(f"<{len(blob) // 4}f", blob))


def drop_table(conn, table: str) -> None:
    conn.execute(f"DROP TABLE IF EXISTS {table}")
