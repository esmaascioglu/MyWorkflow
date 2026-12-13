"""The interoperability contract of sprint 5 (section 3). Every step extends this file.

I1  Python is unchanged: golden snapshot, no tree_sitter on a Python edit.
I4  Old brains keep working: a config without `languages` behaves as ["python"].
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from esworkflow.graph.export import snapshot_text

EXPECTED = Path(__file__).parent.parent / "fixtures" / "expected"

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
