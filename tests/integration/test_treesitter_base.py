"""The tree-sitter base (sprint 5 step 5): lazy loading, time limits, hostile input, fail open."""

from __future__ import annotations

import io
import json
import sys
import time

import pytest

from esworkflow.graph.lang import REGISTRY, treesitter

pytest.importorskip("tree_sitter")


@pytest.fixture(autouse=True)
def fresh_caches():
    treesitter.clear_caches()
    yield
    treesitter.clear_caches()


def test_hostile_malformed_input_is_a_syntax_error():
    data = b"}{)(function class =>=>`"  # 24 bytes
    assert len(data) == 24
    pf = REGISTRY["javascript"].parse(data, "bad.js", "bad")
    assert pf.error and pf.error.startswith("SyntaxError: line 1") and not pf.nodes


def test_hostile_large_input_stops_at_the_time_limit():
    data = "".join(f"function f{i}(a) {{ return a + {i}; }}\n" for i in range(20_000)).encode()
    start = time.perf_counter()
    pf = REGISTRY["javascript"].parse(data, "big.js", "big", limit_ms=50)
    elapsed = (time.perf_counter() - start) * 1000
    assert pf.error == "ParseTimeout: 50 ms" or pf.error.startswith("SyntaxError")
    assert not pf.nodes
    assert elapsed < 1000  # never a hang


def test_parser_is_usable_after_a_timeout():
    big = "".join(f"const v{i} = {i};\n" for i in range(20_000)).encode()
    with pytest.raises(treesitter.ParseTimeout):
        treesitter.parse("javascript", big, 1)
    tree = treesitter.parse("javascript", b"const a = 1;\n", 1000)
    assert not tree.root_node.has_error


def test_query_blocks_for_one_grammar():
    text = "(a) @x\n; only: typescript tsx\n(b) @y\n; end only\n(c) @z\n"
    assert treesitter.query_text(text, "javascript") == "(a) @x\n(c) @z\n"
    assert treesitter.query_text(text, "tsx") == "(a) @x\n(b) @y\n(c) @z\n"


def test_timeout_is_recorded_as_the_file_error(polyglot_brain, monkeypatch):
    from esworkflow.graph.index import index_files

    big = "".join(f"export const v{i} = () => {i};\n" for i in range(20_000))
    (polyglot_brain.repo / "apps/polyglot/huge.ts").write_text(big)
    monkeypatch.setattr("esworkflow.graph.index.INDEX_PARSE_LIMIT_MS", 1)
    report = index_files(polyglot_brain.ctx, ["apps/polyglot/huge.ts"])
    assert report.errors == {"apps/polyglot/huge.ts": "ParseTimeout: 1 ms"}
    assert report.syntax_errors == 1
    row = polyglot_brain.db.execute(
        "SELECT error FROM files WHERE path = 'apps/polyglot/huge.ts'"
    ).fetchone()
    assert row["error"] == "ParseTimeout: 1 ms"


def test_hooks_use_the_short_time_limit(polyglot_brain, monkeypatch):
    seen = []
    real = treesitter.parse

    def spy(grammar, data, limit_ms):
        seen.append(limit_ms)
        return real(grammar, data, limit_ms)

    monkeypatch.setattr(treesitter, "parse", spy)
    from esworkflow.graph.index import index_files

    path = polyglot_brain.repo / "apps/polyglot/report.ts"
    path.write_text(path.read_text() + "\n// edited\n")
    index_files(polyglot_brain.ctx, ["apps/polyglot/report.ts"], session_id="s-1")
    index_files(polyglot_brain.ctx, ["apps/polyglot/report.ts"])  # cache hit: no parse
    path.write_text(path.read_text() + "// again\n")
    index_files(polyglot_brain.ctx, ["apps/polyglot/report.ts"])
    assert seen == [150, 2000]


def test_broken_query_file_fails_open(polyglot_brain, monkeypatch, tmp_path):
    from esworkflow.hooks import main as hook_main

    queries = tmp_path / "typescript" / "queries"
    queries.mkdir(parents=True)
    (queries / "definitions.scm").write_text("(function_declaration name: (nonsense) @n\n")
    monkeypatch.setattr(treesitter, "QUERIES", tmp_path)
    treesitter.clear_caches()  # the brain's first index compiled the real query
    path = polyglot_brain.repo / "apps/polyglot/report.ts"
    path.write_text(path.read_text() + "\n// edited\n")
    payload = {
        "session_id": "broken-query",
        "cwd": str(polyglot_brain.repo),
        "tool_name": "Edit",
        "tool_input": {"file_path": str(path), "old_string": "// edited", "new_string": "//"},
    }
    monkeypatch.setattr(sys, "argv", ["es-hook", "claude", "post-edit"])
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    out = io.StringIO()
    monkeypatch.setattr(sys, "stdout", out)
    with pytest.raises(SystemExit) as exit_info:
        hook_main.main()
    assert exit_info.value.code == 0 and out.getvalue() == ""
    row = polyglot_brain.db.execute(
        "SELECT error FROM hook_log WHERE session_id = 'broken-query' ORDER BY id DESC"
    ).fetchone()
    assert row["error"].startswith("QueryError")
    log = (polyglot_brain.repo / ".es" / "logs" / "hook-errors.log").read_text()
    assert "QueryError" in log
