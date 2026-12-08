"""`es backup` (sprint 4 step 5)."""

import shutil
import stat
from datetime import UTC, datetime, timedelta

import pytest
from click.testing import CliRunner

from esworkflow import backup, db, sessions
from esworkflow.cli import cli
from esworkflow.memory import notes
from tests.conftest import FIXTURE, git

APR = "shop.pricing.rules.apply_pricing_rules"
T0 = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)


def mode(path):
    return stat.S_IMODE(path.stat().st_mode)


def add_notes(brain, n):
    s = sessions.touch(brain.ctx, "b1", "claude")
    for i in range(n):
        notes.add_note(brain.ctx, f"fact number {i} about pricing", "stated", [APR], session=s)


def test_default_root(tmp_path):
    root = backup.default_root(tmp_path / "shop", home=tmp_path / "home")
    assert root.parent == tmp_path / "home" / ".es-backups"
    assert root.name.startswith("shop-") and len(root.name) == len("shop-") + 8


def test_backup_while_another_connection_writes(brain, isolated_home):
    add_notes(brain, 3)
    writer = db.connect(brain.repo / ".es" / "brain.db")
    writer.execute("BEGIN IMMEDIATE")
    writer.execute(
        "INSERT INTO notes(id, kind, text, source, created_at) "
        "VALUES ('n-9999', 'stated', 'not committed', 'developer', 't')"
    )
    try:
        result = backup.make_backup(brain.ctx, now=T0)
    finally:
        writer.execute("ROLLBACK")
        writer.close()
    copy = result.path / "brain.db"
    assert result.path.parent == backup.default_root(brain.repo)
    assert str(result.path).startswith(str(isolated_home))
    conn = db.connect(copy, readonly=True)
    assert conn.execute("SELECT count(*) FROM notes").fetchone()[0] == 3
    assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert not (result.path / "brain.db-wal").exists()
    assert (result.path / "config.toml").is_file() and (result.path / "vault").is_dir()
    for skipped in ("logs", "run", "adapters"):
        assert not (result.path / skipped).exists()
    assert mode(result.path) == 0o700 and mode(copy) == 0o600
    assert all(mode(p) == (0o700 if p.is_dir() else 0o600) for p in result.path.rglob("*"))
    assert result.first


def test_rotation_keeps_n(brain, tmp_path):
    root = tmp_path / "backups"
    made = [
        backup.make_backup(brain.ctx, to=root, keep=2, now=T0 + timedelta(minutes=i))
        for i in range(4)
    ]
    left = sorted(p.name for p in root.iterdir())
    assert left == [made[2].path.name, made[3].path.name]
    assert made[3].removed == [made[1].path] and not made[3].first
    (root / "not-a-backup").mkdir()
    backup.make_backup(brain.ctx, to=root, keep=1, now=T0 + timedelta(hours=1))
    assert sorted(p.name for p in root.iterdir()) == ["20261207T130000Z", "not-a-backup"]


@pytest.fixture
def other_repo(tmp_path):
    repo = tmp_path / "other"
    shutil.copytree(FIXTURE, repo, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    git(repo, "init", "-q", "-b", "main")
    git(repo, "add", "-A")
    git(repo, "-c", "user.name=T", "-c", "user.email=t@example.invalid", "commit", "-qm", "i")
    return repo


def test_restore_into_an_empty_repo(brain, tmp_path, other_repo):
    from esworkflow.adapters.claude_setup import setup_claude

    add_notes(brain, 5)
    setup_claude(brain.ctx, hook_exe=tmp_path / "es-hook", mcp_exe=tmp_path / "es-mcp")
    made = backup.make_backup(brain.ctx, to=tmp_path / "b", now=T0)
    before = backup.counts(brain.ctx.conn)
    calls = []
    result = backup.restore(
        other_repo, made.path, setup=lambda ctx, wanted: calls.append(wanted) or ["ok"]
    )
    assert calls == [["claude"]] and result.messages == ["ok"]
    assert result.counts == before and result.counts["notes"] == 5
    brain2 = other_repo / ".es"
    assert (brain2 / "config.toml").is_file()
    assert sorted(p.name for p in (brain2 / "vault").rglob("*.md")) == sorted(
        p.name for p in (brain.repo / ".es" / "vault").rglob("*.md")
    )
    assert mode(brain2) == 0o700 and mode(brain2 / "brain.db") == 0o600
    assert ".es/" in (other_repo / ".git" / "info" / "exclude").read_text()
    assert git(other_repo, "status", "--porcelain") == ""


def test_restore_refuses_an_existing_brain_unless_forced(brain, tmp_path):
    made = backup.make_backup(brain.ctx, to=tmp_path / "b", now=T0)
    with pytest.raises(backup.BackupError, match="use --force"):
        backup.restore(brain.repo, made.path)
    add_notes(brain, 2)  # newer than the backup: the forced restore keeps a copy of it
    brain.ctx.conn.close()
    result = backup.restore(brain.repo, made.path, force=True, setup=lambda c, w: [])
    assert result.counts["notes"] == 0
    assert result.safety_backup is not None and result.safety_backup.is_dir()
    saved = db.connect(result.safety_backup / "brain.db", readonly=True)
    assert saved.execute("SELECT count(*) FROM notes").fetchone()[0] == 2


def test_restore_rejects_a_folder_that_is_not_a_backup(brain, tmp_path):
    with pytest.raises(backup.BackupError, match="not an es backup"):
        backup.restore(brain.repo, tmp_path)


def test_cli(brain, monkeypatch, tmp_path):
    monkeypatch.chdir(brain.repo)
    runner = CliRunner()
    first = runner.invoke(cli, ["backup", "--to", str(tmp_path / "b")], catch_exceptions=False)
    assert first.exit_code == 0 and "backup written to" in first.output
    assert "owner-only permissions" in first.output
    second = runner.invoke(cli, ["backup", "--to", str(tmp_path / "b")], catch_exceptions=False)
    assert "owner-only" not in second.output  # the notice is shown once
    listed = runner.invoke(cli, ["backup", "--to", str(tmp_path / "b"), "--list"])
    assert listed.exit_code == 0 and "schema 4" in listed.output
    refused = runner.invoke(cli, ["backup", "--restore", str(tmp_path / "b")])
    assert refused.exit_code != 0 and "not an es backup" in refused.output
