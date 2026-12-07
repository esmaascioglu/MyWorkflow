import stat

from esworkflow import db


def test_fresh_database_migrates_to_version_1(tmp_path):
    brain = tmp_path / ".es"
    db.create_brain_folder(brain)
    conn = db.open_brain_db(brain)
    assert db.schema_version(conn) == 1
    tables = {r["name"] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"nodes", "node_versions", "edges", "flags", "rules", "chunks", "hook_log"} <= tables
    rules = {r["id"]: r for r in conn.execute("SELECT * FROM rules")}
    assert set(rules) == {"r-000", "r-001"}
    assert all(r["built_in"] == 1 for r in rules.values())


def test_migrate_twice_changes_nothing(tmp_path):
    conn = db.connect(tmp_path / "brain.db")
    assert db.migrate(conn) == 1
    before = conn.execute("SELECT * FROM rules ORDER BY id").fetchall()
    assert db.migrate(conn) == 1
    after = conn.execute("SELECT * FROM rules ORDER BY id").fetchall()
    assert [tuple(r) for r in before] == [tuple(r) for r in after]
    assert conn.execute("SELECT count(*) FROM meta").fetchone()[0] == 1


def test_wal_mode_and_pragmas(tmp_path):
    conn = db.connect(tmp_path / "brain.db")
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 5000


def test_file_modes(tmp_path):
    brain = tmp_path / ".es"
    db.create_brain_folder(brain)
    db.open_brain_db(brain).close()
    assert stat.S_IMODE(brain.stat().st_mode) == 0o700
    assert stat.S_IMODE((brain / "brain.db").stat().st_mode) == 0o600


def test_fts_triggers_keep_index_in_sync(tmp_path):
    conn = db.connect(tmp_path / "brain.db")
    db.migrate(conn)
    conn.execute(
        "INSERT INTO chunks(kind, ref_id, content_hash, text, token_count) "
        "VALUES ('code', 'a', 'h', 'alpha beta', 3)"
    )
    hits = lambda q: conn.execute(  # noqa: E731
        "SELECT rowid FROM fts_chunks WHERE fts_chunks MATCH ?", (q,)
    ).fetchall()
    assert len(hits("alpha")) == 1
    conn.execute("UPDATE chunks SET text='gamma' WHERE ref_id='a'")
    assert hits("alpha") == [] and len(hits("gamma")) == 1
    conn.execute("DELETE FROM chunks")
    assert hits("gamma") == []


def test_transaction_rolls_back(tmp_path):
    conn = db.connect(tmp_path / "brain.db")
    db.migrate(conn)
    try:
        with db.transaction(conn):
            conn.execute("INSERT INTO meta VALUES ('x', 'y')")
            raise RuntimeError
    except RuntimeError:
        pass
    assert conn.execute("SELECT count(*) FROM meta WHERE key='x'").fetchone()[0] == 0
