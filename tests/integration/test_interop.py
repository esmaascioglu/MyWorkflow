"""The interoperability contract of sprint 5 (section 3). Every step extends this file.

I1  Python is unchanged: golden snapshot, no tree_sitter on a Python edit.
I3  Mixed repositories work: one brain, no id collisions, no edges between languages.
I4  Old brains keep working: a sprint 4 brain migrates without a re-index and gives the same
    answers; a config without `languages` behaves as ["python"].
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from esworkflow.graph.export import snapshot_text

FIXTURES = Path(__file__).parent.parent / "fixtures"
EXPECTED = FIXTURES / "expected"
BRAINS = FIXTURES / "brains"

# The hook path of a Python edit, every event: tree_sitter must never be loaded.
_PY_EDIT_SNIPPET = """
import json, sys
from esworkflow.hooks import main
payload = sys.stdin.read()
for event in ("session-start", "pre-edit", "post-edit", "stop", "pre-compact", "session-end"):
    main.run(["claude", event], payload)
print(json.dumps(sorted(m for m in sys.modules if m.startswith("tree_sitter"))))
"""


def _diff(expected: str, actual: str) -> str:
    want, got = set(expected.splitlines()), set(actual.splitlines())
    missing = sorted(want - got)
    extra = sorted(got - want)
    return "missing:\n  " + "\n  ".join(missing) + "\nextra:\n  " + "\n  ".join(extra)


# ---- I1: Python is unchanged ----------------------------------------------------------------


def test_i1_python_graph_equals_golden_snapshot(brain):
    expected = (EXPECTED / "shop.graph").read_text(encoding="utf-8")
    actual = snapshot_text(brain.ctx)
    assert actual == expected, _diff(expected, actual)


def test_i1_snapshot_detects_a_removed_edge(brain):
    expected = (EXPECTED / "shop.graph").read_text(encoding="utf-8")
    brain.db.execute(
        "DELETE FROM edges WHERE rowid = (SELECT rowid FROM edges WHERE type = 'calls' LIMIT 1)"
    )
    assert snapshot_text(brain.ctx) != expected


def test_i1_python_edit_never_imports_tree_sitter(brain):
    path = brain.repo / "apps/shop/shop/pricing/rules.py"
    payload = json.dumps(
        {
            "session_id": "interop-i1",
            "cwd": str(brain.repo),
            "tool_name": "Edit",
            "tool_input": {
                "file_path": str(path),
                "old_string": "    floor = _segment_floor(segment)",
                "replace_all": False,
            },
        }
    )
    result = subprocess.run(
        [sys.executable, "-c", _PY_EDIT_SNIPPET],
        input=payload,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == []


# ---- I4: old brains keep working ------------------------------------------------------------


def test_i4_config_without_languages_is_python_only(brain):
    import tomllib

    from esworkflow.brain import open_ctx

    raw = tomllib.loads((brain.repo / ".es" / "config.toml").read_text(encoding="utf-8"))
    assert "languages" not in raw.get("project", {})  # a sprint 4 config
    ctx = open_ctx(brain.repo)
    try:
        assert ctx.config.languages == ("python",)
        assert snapshot_text(ctx) == (EXPECTED / "shop.graph").read_text(encoding="utf-8")
    finally:
        ctx.conn.close()


def _volatile(key: str) -> bool:
    return key in ("root", "brain") or key.endswith("_7d")


@pytest.fixture
def sprint4_repo(sample_repo):
    """The fixture repository with the brain the sprint 4 code (517b9b3) built for it: init with
    scope `apps/shop`, a red and an orange flag, one mistake."""
    brain = sample_repo / ".es"
    brain.mkdir(mode=0o700)
    shutil.copy(BRAINS / "sprint4.db", brain / "brain.db")
    shutil.copy(BRAINS / "sprint4.config.toml", brain / "config.toml")
    return sample_repo


def test_i4_sprint4_brain_migrates_and_gives_the_same_answers(sprint4_repo):
    import sqlite3

    from esworkflow.brain import open_ctx
    from esworkflow.cards.card import build_card
    from esworkflow.graph.impact import impact
    from esworkflow.graph.index import sync_with_git
    from esworkflow.overview import status

    stored = sqlite3.connect(sprint4_repo / ".es" / "brain.db")
    before_version = stored.execute(
        "SELECT value FROM meta WHERE key = 'schema_version'"
    ).fetchone()[0]
    stored.close()
    assert before_version == "5"

    expected = json.loads((BRAINS / "sprint4.answers.json").read_text(encoding="utf-8"))
    ctx = open_ctx(sprint4_repo)
    try:
        version = ctx.conn.execute("SELECT value FROM meta WHERE key = 'schema_version'")
        assert version.fetchone()[0] == "6"
        snapshots = ctx.conn.execute("SELECT count(*) FROM snapshots").fetchone()[0]
        report = sync_with_git(ctx)  # every stored hash still matches: nothing is re-indexed
        assert report.files_parsed == 0 and not report.changed
        assert ctx.conn.execute("SELECT count(*) FROM snapshots").fetchone()[0] == snapshots

        now = json.loads(json.dumps(status(ctx), default=str))
        want = {k: v for k, v in expected["status"].items() if not _volatile(k)}
        assert {k: v for k, v in now.items() if not _volatile(k) and k in want} == want
        rows = impact(ctx, ["shop.pricing.rules.apply_pricing_rules"], hops=2).rows
        got = [[r.node_id, r.distance, r.direction, r.via, r.flag, r.path] for r in rows]
        assert got == expected["impact"]
        for node_id, text in expected["cards"].items():
            assert build_card(ctx, node_id, "full").text == text
        assert snapshot_text(ctx) == (EXPECTED / "shop.graph").read_text(encoding="utf-8")
        langs = {r[0] for r in ctx.conn.execute("SELECT DISTINCT language FROM nodes")}
        assert langs <= {"python", ""}
    finally:
        ctx.conn.close()


# ---- I3: mixed repositories ------------------------------------------------------------------


def test_i3_polyglot_brain_holds_every_language_without_collisions(polyglot_brain):
    rows = polyglot_brain.db.execute(
        "SELECT nv.node_id, nv.path, n.language FROM node_versions nv "
        "JOIN nodes n ON n.id = nv.node_id WHERE nv.valid_to IS NULL"
    ).fetchall()
    ids = [r["node_id"] for r in rows]
    assert len(ids) == len(set(ids))  # one current version per id
    by_id = {r["node_id"]: (r["path"], r["language"]) for r in rows}
    assert by_id["report"] == ("apps/polyglot/report.py", "python")
    assert by_id["shop.models"][1] == "python"
    collisions = polyglot_brain.db.execute(
        "SELECT count(*) FROM node_versions WHERE node_id = 'report'"
    ).fetchone()[0]
    assert collisions == 1


def test_i3_python_import_of_a_typescript_module_stays_unlinked(polyglot_brain):
    """`web_link.py` imports `src.money`, which only the TypeScript side defines."""
    from esworkflow.graph.index import index_files

    db, ctx = polyglot_brain.db, polyglot_brain.ctx

    def targets():
        return {
            r["target"]
            for r in db.execute(
                "SELECT target FROM edges WHERE valid_to IS NULL AND source LIKE 'web_link%'"
            )
        }

    # Before the TypeScript module exists in the brain, the import is an external module.
    if "src.money" not in {r[0] for r in db.execute("SELECT id FROM nodes WHERE external=0")}:
        assert {"src.money", "src.money.formatPrice"} <= targets()
        # Simulate the TypeScript module (the adapter arrives in step 6).
        snap = db.execute(
            "INSERT INTO snapshots(branch, commit_sha, dirty, kind, created_at) "
            "VALUES ('main', NULL, 1, 'incremental', 't')"
        ).lastrowid
        for node_id, kind in (("src.money", "module"), ("src.money.formatPrice", "function")):
            db.execute(
                "INSERT INTO nodes(id, kind, external, language) VALUES (?, ?, 0, 'typescript') "
                "ON CONFLICT(id) DO UPDATE SET kind = excluded.kind, external = 0, "
                "language = 'typescript'",
                (node_id, kind),
            )
            db.execute(
                "INSERT INTO node_versions(node_id, branch, content_hash, text, path, "
                "start_line, end_line, valid_from) VALUES (?, 'main', 'h', 'x', "
                "'apps/shop-web/src/money.ts', 1, 1, ?)",
                (node_id, snap),
            )
        path = polyglot_brain.repo / "apps/polyglot/web_link.py"
        path.write_text(path.read_text() + "\n# touched\n")
        index_files(ctx, ["apps/polyglot/web_link.py"])
    found = targets()
    assert "src.money" not in found and "src.money.formatPrice" not in found
    assert {"unresolved:src.money", "unresolved:src.money.formatPrice"} <= found
