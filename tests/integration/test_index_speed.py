"""Sprint 5 step 11: what keeps an edit hook fast on large repositories, kept correct."""

import pytest

from esworkflow.graph import index as index_mod
from esworkflow.graph.index import full_index, index_files, interface_hash

MODULES = (
    "SELECT path, node_id FROM node_versions nv JOIN nodes n ON n.id = nv.node_id "
    "WHERE nv.valid_to IS NULL AND n.kind = 'module'"
)


def _edges_from(brain, source: str) -> list[str]:
    return sorted(
        r[0]
        for r in brain.db.execute(
            "SELECT target FROM edges WHERE valid_to IS NULL AND source = ? AND type = 'calls'",
            (source,),
        )
    )


def _count_parses(monkeypatch) -> list[str]:
    parsed: list[str] = []
    real = index_mod.parse_text

    def counting(ctx, source, rel_path, ids=None, **kwargs):
        parsed.append(rel_path)
        return real(ctx, source, rel_path, ids, **kwargs)

    monkeypatch.setattr(index_mod, "parse_text", counting)
    return parsed


def test_a_body_edit_resolves_no_other_file(shop_web_brain, monkeypatch):
    """The file's interface (ids, kinds, module and export bindings, bases) is unchanged."""
    b = shop_web_brain
    parsed = _count_parses(monkeypatch)
    path = b.repo / "apps/shop-web/src/cart/total.ts"
    path.write_text(path.read_text().replace("reduce(sum, 0);", "reduce(sum, 0) + 0;"))
    report = index_files(b.ctx, ["apps/shop-web/src/cart/total.ts"], session_id="s")
    assert "src.cart.total.cartTotal" in report.modified
    assert parsed == ["apps/shop-web/src/cart/total.ts"]
    assert "src.cart.total.cartTotal" in _edges_from(b, "src.api.offers.bestOffer")


def test_an_interface_change_resolves_the_importers_from_the_pass1_cache(
    shop_web_brain, monkeypatch
):
    b = shop_web_brain
    parsed = _count_parses(monkeypatch)
    path = b.repo / "apps/shop-web/src/cart/total.ts"
    original = path.read_text()
    path.write_text(original.replace("export const cartTotal", "export const sumTotal"))
    index_files(b.ctx, ["apps/shop-web/src/cart/total.ts"], session_id="s")
    # the importers were resolved again (the edge is gone) without being parsed again
    assert "unresolved:cartTotal" in _edges_from(b, "src.api.offers.bestOffer")
    assert parsed == ["apps/shop-web/src/cart/total.ts"]
    path.write_text(original)
    index_files(b.ctx, ["apps/shop-web/src/cart/total.ts"], session_id="s")
    assert "src.cart.total.cartTotal" in _edges_from(b, "src.api.offers.bestOffer")


def test_a_stale_pass1_row_is_not_used(shop_web_brain, monkeypatch):
    """A row whose file hash no longer matches the file (edited outside the hooks) is parsed."""
    from esworkflow.graph import pass1_cache

    b = shop_web_brain
    b.db.execute("UPDATE pass1_cache SET cache_key = '0:old'")
    parsed = _count_parses(monkeypatch)
    path = b.repo / "apps/shop-web/src/cart/total.ts"
    path.write_text(path.read_text().replace("export const cartTotal", "export const sumTotal"))
    index_files(b.ctx, ["apps/shop-web/src/cart/total.ts"], session_id="s")
    assert len(parsed) > 1  # the importers were parsed: their cache rows did not match
    row = b.db.execute(
        "SELECT cache_key FROM pass1_cache WHERE path = 'apps/shop-web/src/api/offers.mjs'"
    ).fetchone()
    assert row[0].startswith(pass1_cache.PASS1_FORMAT + ":sha")


def test_pass1_round_trip_keeps_what_resolution_reads(shop_web_brain):
    from esworkflow.graph import pass1_cache
    from esworkflow.graph.index import parse_text

    b = shop_web_brain
    rel = "apps/shop-web/src/cart/cart.ts"
    pf = parse_text(b.ctx, (b.repo / rel).read_bytes(), rel)
    back = pass1_cache.loads(rel, pf.module_id, pass1_cache.dumps(pf))
    assert back.raw_refs == pf.raw_refs and back.bindings == pf.bindings
    assert [(n.id, n.kind, n.parent, n.start_line) for n in back.nodes] == [
        (n.id, n.kind, n.parent, n.start_line) for n in pf.nodes
    ]
    assert interface_hash(back) == interface_hash(pf)


def test_hooks_skip_the_edge_totals(shop_web_brain):
    b = shop_web_brain
    path = b.repo / "apps/shop-web/src/money.ts"
    path.write_text(path.read_text() + "\n// more\n")
    hook = index_files(b.ctx, ["apps/shop-web/src/money.ts"], session_id="s")
    assert hook.edges_total == 0
    assert full_index(b.ctx).edges_total > 0


def test_a_new_python_file_still_renames_a_colliding_typescript_module(polyglot_brain):
    """Hooks read only their own files' hashes; a new file still triggers the id plan."""
    pytest.importorskip("tree_sitter")
    b = polyglot_brain
    ids = dict(b.db.execute(MODULES))
    ts_path = next(p for p in ids if p.endswith("apps/shop-web/src/money.ts"))
    assert ids[ts_path] == "src.money"
    new = b.repo / "apps/shop-web/src/money.py"
    new.write_text("def f():\n    return 1\n")
    cfg_scope = b.ctx.config.scope
    if not any(new.as_posix().endswith(s + "/src/money.py") for s in cfg_scope):
        pytest.skip("the Python file is outside the Python scope of this brain")
    index_files(b.ctx, ["apps/shop-web/src/money.py"], session_id="s")
    after = dict(b.db.execute(MODULES))
    assert after[ts_path] == "src.money~ts"
