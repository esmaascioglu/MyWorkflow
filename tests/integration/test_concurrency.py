"""Hardening (sprint 4 step 7.1): writers in several processes share one brain."""

import subprocess
import sys

APR = "shop.pricing.rules.apply_pricing_rules"

WRITER = """
import sys
from pathlib import Path
from esworkflow import sessions
from esworkflow.brain import open_ctx
from esworkflow.memory import mistakes, notes

repo, tag = Path(sys.argv[1]), sys.argv[2]
ctx = open_ctx(repo)
s = sessions.touch(ctx, "conc-" + tag, "claude")
for i in range(200):
    notes.add_note(ctx, f"{tag} fact {i}", "stated", [sys.argv[3]], session=s)
    if i % 4 == 0:
        mistakes.log_mistake(
            ctx, "other", f"{tag} slip {i}", "", [sys.argv[3]], detected_by="self", session=s
        )
ctx.close()
"""

INDEXER = """
import sys
from esworkflow.cli import cli
for _ in range(3):
    try:
        cli(["index", "--rebuild"], standalone_mode=False)
    except SystemExit as exc:
        if exc.code:
            raise
"""


def test_two_writers_and_an_indexer(brain, monkeypatch):
    brain.ctx.conn.close()
    monkeypatch.chdir(brain.repo)
    procs = [
        subprocess.Popen(
            [sys.executable, "-c", WRITER, str(brain.repo), tag, APR],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for tag in ("a", "b")
    ]
    procs.append(
        subprocess.Popen(
            [sys.executable, "-c", INDEXER],
            cwd=brain.repo,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
    )
    outputs = [p.communicate(timeout=300) for p in procs]
    for p, (_, err) in zip(procs, outputs, strict=True):
        assert p.returncode == 0, err
        assert "locked" not in err
    from esworkflow.brain import open_ctx

    ctx = open_ctx(brain.repo)
    try:
        count = lambda sql: ctx.conn.execute(sql).fetchone()[0]  # noqa: E731
        assert count("SELECT count(*) FROM notes") == 400
        assert count("SELECT count(*) FROM mistakes") == 100
        assert count("SELECT count(DISTINCT id) FROM notes") == 400
        assert count("SELECT count(*) FROM note_nodes") == 400
        assert count("SELECT count(*) FROM chunks WHERE kind = 'note' AND ref_id LIKE 'n-%'") == 400
        assert count("SELECT count(*) FROM chunks WHERE kind = 'mistake'") == 100
        assert count("SELECT count(*) FROM nodes") > 0
    finally:
        ctx.close()


def test_rebuild_keeps_chunks_written_after_its_snapshot(brain, monkeypatch):
    """A note written by another process between the read of the wanted chunks and the write
    transaction of the rebuild keeps its chunk; a retired note loses it."""
    from esworkflow import sessions
    from esworkflow.embed import chunks
    from esworkflow.memory import notes

    s = sessions.touch(brain.ctx, "late", "claude")
    gone = notes.add_note(brain.ctx, "this note will be retired", "stated", [APR], session=s)
    snapshot = chunks._wanted(brain.ctx)  # taken before the late note exists
    late = notes.add_note(brain.ctx, "written while the rebuild ran", "stated", [APR], session=s)
    notes.retire(brain.ctx, gone)
    monkeypatch.setattr(chunks, "_wanted", lambda ctx: snapshot)
    chunks.rebuild_chunks(brain.ctx)
    refs = {r[0] for r in brain.db.execute("SELECT ref_id FROM chunks WHERE kind = 'note'")}
    assert late in refs
    # the retired note is in the stale snapshot, so it is re-added here; the next rebuild with
    # a fresh read removes it
    monkeypatch.undo()
    chunks.rebuild_chunks(brain.ctx)
    refs = {r[0] for r in brain.db.execute("SELECT ref_id FROM chunks WHERE kind = 'note'")}
    assert late in refs and gone not in refs
