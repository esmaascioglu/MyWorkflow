import json

from esworkflow.brain import open_ctx
from esworkflow.graph.export import export_graph
from esworkflow.graph.index import full_index, index_files, sync_with_git
from tests.conftest import git

RULES = "apps/shop/shop/pricing/rules.py"


def current(conn, branch, node_id):
    return conn.execute(
        "SELECT * FROM node_versions WHERE branch=? AND node_id=? AND valid_to IS NULL",
        (branch, node_id),
    ).fetchall()


def all_versions(conn, node_id):
    return conn.execute("SELECT * FROM node_versions WHERE node_id=?", (node_id,)).fetchall()


def edge_targets(conn, branch, source, type_="calls"):
    rows = conn.execute(
        "SELECT target FROM edges WHERE branch=? AND source=? AND type=? AND valid_to IS NULL",
        (branch, source, type_),
    ).fetchall()
    return [r["target"] for r in rows]


def test_second_full_index_parses_nothing(brain):
    ctx = brain.ctx
    snaps = ctx.conn.execute("SELECT count(*) FROM snapshots").fetchone()[0]
    report = full_index(ctx)
    assert report.files_parsed == 0
    assert report.cache_hits == report.files_seen > 0
    assert report.snapshot_id is None
    assert report.edges_total > 0  # totals are reported even when nothing changed
    assert ctx.conn.execute("SELECT count(*) FROM snapshots").fetchone()[0] == snaps


def test_scope_excludes_other_apps(brain):
    paths = {r["path"] for r in brain.db.execute("SELECT path FROM files")}
    assert paths and all(p.startswith("apps/shop/") for p in paths)
    assert not brain.db.execute("SELECT 1 FROM nodes WHERE id LIKE '%other%'").fetchall()


def test_changed_function_body_gives_one_new_version(brain):
    ctx = brain.ctx
    path = brain.repo / RULES
    path.write_text(path.read_text().replace("return SEGMENT_FLOORS[segment]", "return 1.0"))
    report = index_files(ctx, [RULES])
    assert report.files_parsed == 1
    assert report.modified == ["shop.pricing.rules._segment_floor"]
    versions = all_versions(ctx.conn, "shop.pricing.rules._segment_floor")
    assert len(versions) == 2
    assert sum(1 for v in versions if v["valid_to"] is None) == 1
    assert len(all_versions(ctx.conn, "shop.pricing.rules.region_adj")) == 1


def test_blank_line_moves_without_new_version(brain):
    ctx = brain.ctx
    path = brain.repo / RULES
    before = current(ctx.conn, ctx.branch, "shop.pricing.rules.region_adj")[0]["start_line"]
    text = path.read_text().replace("def region_adj(", "\ndef region_adj(")
    path.write_text(text)
    report = index_files(ctx, [RULES])
    assert report.modified == [] and report.added == []
    rows = current(ctx.conn, ctx.branch, "shop.pricing.rules.region_adj")
    assert rows[0]["start_line"] == before + 1
    assert len(all_versions(ctx.conn, "shop.pricing.rules.region_adj")) == 1


def test_deleted_callee_becomes_unresolved_and_back(brain):
    ctx = brain.ctx
    path = brain.repo / RULES
    original = path.read_text()
    caller = "tests.pricing.test_rules.test_floor"
    assert "shop.pricing.rules.apply_pricing_rules" in edge_targets(ctx.conn, ctx.branch, caller)

    start = original.index("def apply_pricing_rules(")
    end = original.index("def region_adj(")
    path.write_text(original[:start] + original[end:])
    index_files(ctx, [RULES])
    targets = edge_targets(ctx.conn, ctx.branch, caller)
    assert "shop.pricing.rules.apply_pricing_rules" not in targets
    assert any(t.startswith("unresolved:") and "apply_pricing_rules" in t for t in targets)

    path.write_text(original)
    index_files(ctx, [RULES])
    targets = edge_targets(ctx.conn, ctx.branch, caller)
    assert "shop.pricing.rules.apply_pricing_rules" in targets
    assert not any(t.startswith("unresolved:") for t in targets)


def test_deleted_file_closes_its_nodes(brain):
    ctx = brain.ctx
    (brain.repo / "apps/shop/shop/utils.py").unlink()
    report = sync_with_git(ctx)
    assert "shop.utils.clamp" in report.deleted
    assert current(ctx.conn, ctx.branch, "shop.utils.clamp") == []
    assert not ctx.conn.execute("SELECT 1 FROM files WHERE path LIKE '%utils.py'").fetchall()
    targets = edge_targets(ctx.conn, ctx.branch, "shop.pricing.rules.apply_pricing_rules")
    assert "shop.utils.clamp" not in targets


def test_syntax_error_is_reported_and_keeps_old_versions(brain):
    ctx = brain.ctx
    (brain.repo / RULES).write_text("def broken(:\n")
    (brain.repo / "apps/shop/shop/extra.py").write_text("def fresh():\n    return 1\n")
    report = sync_with_git(ctx)
    assert report.syntax_errors == 1 and RULES in report.errors
    assert "shop.extra.fresh" in report.added
    assert current(ctx.conn, ctx.branch, "shop.pricing.rules.region_adj")


def test_second_branch_in_linked_worktree_is_separate(brain, tmp_path):
    ctx = brain.ctx
    before = ctx.conn.execute("SELECT count(*) FROM node_versions WHERE branch='main'").fetchone()[
        0
    ]
    wt = tmp_path / "wt"
    git(brain.repo, "worktree", "add", "-q", "-b", "feature", str(wt))
    (wt / RULES).write_text((wt / RULES).read_text().replace("return 1.0", "return 2.0"))
    (wt / RULES).write_text(
        (wt / RULES).read_text().replace("return SEGMENT_FLOORS[segment]", "return 0")
    )
    wctx = open_ctx(wt)
    assert wctx.branch == "feature" and wctx.brain == ctx.brain
    report = full_index(wctx)
    assert report.files_parsed > 0
    after = ctx.conn.execute("SELECT count(*) FROM node_versions WHERE branch='main'").fetchone()[0]
    assert after == before
    rows = current(ctx.conn, "main", "shop.pricing.rules._segment_floor")
    assert "SEGMENT_FLOORS[segment]" in rows[0]["text"]
    rows = current(ctx.conn, "feature", "shop.pricing.rules._segment_floor")
    assert "return 0" in rows[0]["text"]
    wctx.close()


def test_export(brain, tmp_path):
    out = tmp_path / "g" / "graph.json"
    stats = export_graph(brain.ctx, out)
    data = json.load(out.open())
    assert {"directed", "multigraph", "graph", "nodes", "edges"} <= set(data)
    assert data["graph"]["id_scheme"] == "python-fqn-v1"
    assert data["graph"]["scope"] == ["apps/shop"]
    ids = {n["id"] for n in data["nodes"]}
    assert all(e["source"] in ids and e["target"] in ids for e in data["edges"])
    assert stats["nodes"] == len(data["nodes"])
    assert json.load((tmp_path / "g" / "stats.json").open())["edges"] == len(data["edges"])


def test_contains_ancestors_are_id_prefixes(brain):
    """`query.effective_flag` relies on this to skip the ancestor walk."""
    rows = brain.db.execute(
        "SELECT source, target FROM edges WHERE type = 'contains' AND valid_to IS NULL"
    ).fetchall()
    assert rows
    assert all(r["target"].startswith(r["source"] + ".") for r in rows)
