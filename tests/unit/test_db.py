import sqlite3
import stat

import pytest

from esworkflow import db

LATEST = db.migrations()[-1][0]  # 6 since sprint 5


def test_fresh_database_migrates_to_latest(tmp_path):
    brain = tmp_path / ".es"
    db.create_brain_folder(brain)
    conn = db.open_brain_db(brain)
    assert db.schema_version(conn) == LATEST
    tables = {r["name"] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"nodes", "node_versions", "edges", "flags", "rules", "chunks", "hook_log"} <= tables
    rules = {r["id"]: r for r in conn.execute("SELECT * FROM rules")}
    assert set(rules) == {"r-000", "r-001"}
    assert all(r["built_in"] == 1 for r in rules.values())


def test_migrate_twice_changes_nothing(tmp_path):
    conn = db.connect(tmp_path / "brain.db")
    assert db.migrate(conn) == LATEST
    before = conn.execute("SELECT * FROM rules ORDER BY id").fetchall()
    assert db.migrate(conn) == LATEST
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


def test_sprint1_database_migrates_to_latest_without_losing_rows(tmp_path):
    conn = db.connect(tmp_path / "brain.db")
    assert db.migrate(conn, target=1) == 1
    conn.execute(
        "INSERT INTO sessions(id, provider, worktree, branch, started_at, last_seen_at) "
        "VALUES ('s1', 'claude', '/w', 'main', 't', 't')"
    )
    conn.execute(
        "INSERT INTO flags(node_id, level, reason, set_by, set_at) "
        "VALUES ('a.b', 'red', 'r', 'cli', 't')"
    )
    assert db.migrate(conn) == LATEST
    assert db.schema_version(conn) == LATEST
    row = conn.execute("SELECT * FROM sessions WHERE id = 's1'").fetchone()
    assert row["provider"] == "claude" and row["last_message"] is None
    assert conn.execute("SELECT count(*) FROM flags").fetchone()[0] == 1
    assert conn.execute("SELECT count(*) FROM rules WHERE built_in = 1").fetchone()[0] == 2
    tables = {r["name"] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {
        "approvals",
        "notes",
        "note_nodes",
        "lessons",
        "mistakes",
        "mistake_nodes",
        "reviews",
        "episodes",
        "handoffs",
        "claims",
        "card_cache",
        "tool_log",
    } <= tables


def test_sprint2_database_migrates_to_version_3(tmp_path):
    conn = db.connect(tmp_path / "brain.db")
    assert db.migrate(conn, target=2) == 2
    conn.execute("INSERT INTO docs(doc_id, path, type) VALUES ('d1', '15-Symbols/x.md', 'symbol')")
    conn.execute(
        "INSERT INTO notes(id, kind, text, source, created_at) "
        "VALUES ('n-0001', 'stated', 'a fact', 'developer', 't')"
    )
    assert db.migrate(conn) == LATEST
    row = conn.execute("SELECT * FROM docs").fetchone()
    assert row["doc_id"] == "d1" and row["mtime"] is None and row["frontmatter"] is None
    assert conn.execute("SELECT count(*) FROM notes").fetchone()[0] == 1
    tables = {r["name"] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"embed_models", "embed_cache", "chunk_vectors", "enrich_cache", "jobs"} <= tables


def test_sprint3_database_migrates_to_latest(tmp_path):
    conn = db.connect(tmp_path / "brain.db")
    assert db.migrate(conn, target=3) == 3
    conn.execute(
        "INSERT INTO handoffs(session_id, provider, goal, created_at) "
        "VALUES ('s', 'claude', 'g', 't')"
    )
    assert db.migrate(conn) == LATEST
    assert conn.execute("SELECT rating FROM handoffs").fetchone()[0] is None
    conn.execute(
        "INSERT INTO test_runs(rule_id, trigger, passed, seconds, created_at) "
        "VALUES ('r-001', 'check', 1, 0.5, 't')"
    )
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE handoffs SET rating = 'meh'")


def test_sprint4_database_gets_the_query_cache(tmp_path):
    conn = db.connect(tmp_path / "brain.db")
    assert db.migrate(conn, target=4) == 4
    assert db.migrate(conn) == LATEST
    conn.execute(
        "INSERT INTO query_cache(query_hash, model_key, embedding, used_at) "
        "VALUES ('h', 'm', x'00', 't')"
    )


def test_sprint4_database_gets_languages(tmp_path):
    conn = db.connect(tmp_path / "brain.db")
    assert db.migrate(conn, target=5) == 5
    conn.execute("INSERT INTO nodes(id, kind, external) VALUES ('shop.models', 'module', 0)")
    conn.execute("INSERT INTO nodes(id, kind, external) VALUES ('unresolved:x()', 'unresolved', 0)")
    conn.execute(
        "INSERT INTO files(path, branch, content_hash, indexed_at) "
        "VALUES ('a.py', 'main', 'h', 't')"
    )
    assert db.migrate(conn) == 7
    rows = {r["id"]: r for r in conn.execute("SELECT id, language, source_kind FROM nodes")}
    assert rows["shop.models"]["language"] == "python"
    assert rows["shop.models"]["source_kind"] is None
    assert rows["unresolved:x()"]["language"] == ""
    assert conn.execute("SELECT language FROM files").fetchone()[0] == "python"
