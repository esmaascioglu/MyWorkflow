"""All database access goes through this package.

Connections run in autocommit mode (`isolation_level=None`); write paths group their statements
with `transaction(conn)`. Standard library only: hooks import this module.
"""

from __future__ import annotations

import os
import re
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

DB_NAME = "brain.db"
MIGRATIONS_DIR = Path(__file__).parent / "migrations"
_MIGRATION_RE = re.compile(r"^(\d{3})_[\w-]+\.sql$")


def create_brain_folder(brain: Path) -> None:
    """Create `.es/` with mode 0700 (tightening it if it already exists)."""
    brain.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(brain, 0o700)


def connect(path: Path, *, readonly: bool = False) -> sqlite3.Connection:
    path = Path(path)
    if readonly:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, isolation_level=None)
    else:
        if not path.exists():
            fd = os.open(path, os.O_CREAT | os.O_WRONLY, 0o600)
            os.close(fd)
        conn = sqlite3.connect(path, isolation_level=None)
    conn.row_factory = sqlite3.Row
    if not readonly:
        conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """BEGIN IMMEDIATE ... COMMIT, or ROLLBACK on error. Nested use joins the outer transaction."""
    if conn.in_transaction:
        yield conn
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")


def schema_version(conn: sqlite3.Connection) -> int:
    row = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='meta'"
    ).fetchone()
    if row is None:
        return 0
    row = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
    return int(row["value"]) if row else 0


def migrations() -> list[tuple[int, Path]]:
    found = []
    for file in MIGRATIONS_DIR.iterdir():
        match = _MIGRATION_RE.match(file.name)
        if match:
            found.append((int(match.group(1)), file))
    return sorted(found)


def migrate(conn: sqlite3.Connection, target: int | None = None) -> int:
    """Apply every migration above the current version (up to `target`), each in one
    transaction."""
    current = schema_version(conn)
    for number, file in migrations():
        if number <= current or (target is not None and number > target):
            continue
        script = file.read_text(encoding="utf-8")
        # executescript() would commit on its own; wrap the script so it is all or nothing.
        try:
            conn.executescript(f"BEGIN IMMEDIATE;\n{script}\n")
            conn.execute(
                "INSERT INTO meta(key, value) VALUES ('schema_version', ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (str(number),),
            )
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        current = number
    return current


def open_brain_db(brain: Path, *, readonly: bool = False) -> sqlite3.Connection:
    """Connect to `<brain>/brain.db` and bring it up to date (unless read-only)."""
    conn = connect(brain / DB_NAME, readonly=readonly)
    if not readonly:
        migrate(conn)
    return conn
