"""The TypeScript/JavaScript adapter on the `apps/shop-web` fixture (sprint 5 steps 6 to 8).

`tests/fixtures/expected/shop-web.graph` was written by hand from reading the fixture, before
the extractor existed. The graph of the brain must equal it line for line.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from esworkflow.graph.export import snapshot_text

pytest.importorskip("tree_sitter")

EXPECTED = Path(__file__).parent.parent / "fixtures" / "expected" / "shop-web.graph"

DOCS = {
    "src.index": "Public entry of the shop web helpers.",
    "src.money": "Money helpers for the shop web frontend.",
    "src.money.formatPrice": "Format a price in cents for display.",
    "src.money.Money": "An amount of money in cents.",
    "src.cart.index": "The public names of the cart folder.",
    "src.cart.base.BaseCart": "Base of every cart.",
    "src.cart.base.BaseCart.reset": "Empty the cart.",
    "src.cart.base.label": "A label for a number of items.",
    "src.cart.cart.Cart": "A shopping cart in the browser.",
    "src.cart.total": "Totals of a cart.",
    "src.cart.total.Priced": "Something that has a total price.",
    "src.cart.total.cartTotal": "Sum the item prices of a cart.",
    "src.cart.total.label": "A label for a total.",
    "src.api.client.fetchOffer": "Fetch an offer and format its price.",
    "src.api.offers.bestOffer": "The best offer for a list of item prices.",
    "src.ui.CartView.CartView": "The cart summary shown in the header.",
    "src.ui.Badge.Badge": "A small count badge.",
}


def _lines(text: str, prefix: str) -> list[str]:
    return [line for line in text.splitlines() if line.startswith(prefix)]


# ---- step 6: definitions --------------------------------------------------------------------


def test_every_expected_node_and_no_other(shop_web_brain):
    expected = _lines(EXPECTED.read_text(encoding="utf-8"), "node ")
    actual = _lines(snapshot_text(shop_web_brain.ctx), "node ")
    assert actual == expected, (
        f"missing: {sorted(set(expected) - set(actual))}\n"
        f"extra: {sorted(set(actual) - set(expected))}"
    )


def test_docs_are_the_first_jsdoc_line(shop_web_brain):
    rows = shop_web_brain.db.execute(
        "SELECT node_id, doc FROM node_versions WHERE valid_to IS NULL AND doc IS NOT NULL"
    )
    assert {r["node_id"]: r["doc"] for r in rows} == DOCS


def test_overloads_wrappers_and_left_out_files(shop_web_brain):
    db = shop_web_brain.db
    format_price = db.execute(
        "SELECT count(*) FROM node_versions WHERE node_id = 'src.money.formatPrice'"
    ).fetchone()[0]
    assert format_price == 1  # two overload signatures and one implementation: one node
    row = db.execute(
        "SELECT n.kind, n.source_kind, nv.text FROM node_versions nv JOIN nodes n "
        "ON n.id = nv.node_id WHERE nv.node_id = 'src.cart.total.cartTotal'"
    ).fetchone()
    assert (row["kind"], row["source_kind"]) == ("function", "arrow")
    assert row["text"].startswith("export const cartTotal = ((items")
    assert row["text"].rstrip().endswith("}) as Totaler;")
    paths = {r["path"] for r in db.execute("SELECT path FROM files")}
    assert not [p for p in paths if "node_modules" in p or "/dist/" in p or p.endswith(".d.ts")]
    assert "apps/shop-web/src/ui/CartView.tsx" in paths
    languages = dict(db.execute("SELECT path, language FROM files"))
    assert languages["apps/shop-web/src/money.js"] == "javascript"
    assert languages["apps/shop-web/src/money.ts"] == "typescript"


def test_getter_and_setter_collide_like_a_property(shop_web_brain):
    from esworkflow.graph.lang import REGISTRY

    data = (shop_web_brain.repo / "apps/shop-web/src/cart/cart.ts").read_bytes()
    pf = REGISTRY["typescript"].parse(data, "apps/shop-web/src/cart/cart.ts", "src.cart.cart")
    assert pf.collisions == 1
    size = [n for n in pf.nodes if n.id == "src.cart.cart.Cart.size"]
    assert len(size) == 1 and "set size" in size[0].text


def test_test_files_and_test_nodes():
    from esworkflow.graph.lang import REGISTRY

    ts = REGISTRY["typescript"]
    assert ts.is_test_file("apps/shop-web/tests/cart.test.ts")
    assert ts.is_test_file("apps/shop-web/tests/__tests__/money.spec.tsx")
    assert ts.is_test_file("web/__tests__/helpers/setup.ts")
    assert not ts.is_test_file("apps/shop-web/src/cart/cart.ts")
    assert ts.is_test_node("tests.cart_test", "module", "apps/shop-web/tests/cart.test.ts")
    assert not ts.is_test_node("src.cart.cart", "module", "apps/shop-web/src/cart/cart.ts")


def test_dotted_prefix_rule_holds_for_typescript_ids(shop_web_brain):
    """I8: a `contains` ancestor's id is a dotted prefix of its children's ids."""
    db = shop_web_brain.db
    ids = [r[0] for r in db.execute("SELECT node_id FROM node_versions WHERE valid_to IS NULL")]
    modules = {r[0] for r in db.execute("SELECT id FROM nodes WHERE kind = 'module'")}
    for node_id in ids:
        parts = node_id.split(".")
        prefixes = [".".join(parts[:i]) for i in range(1, len(parts))]
        assert node_id in modules or any(p in modules for p in prefixes), node_id
    for r in db.execute("SELECT source, target FROM edges WHERE type = 'contains'"):
        assert r["target"].startswith(r["source"] + "."), (r["source"], r["target"])


def test_module_ids_keep_index_and_replace_dots():
    from esworkflow.graph.lang.typescript import ts_module_id

    roots = ["apps/shop-web"]
    assert ts_module_id("apps/shop-web/src/cart/index.ts", roots, []) == "src.cart.index"
    assert ts_module_id("apps/shop-web/tests/basic.test.tsx", roots, []) == "tests.basic_test"
    assert ts_module_id("apps/shop-web/a.b/c.d.mjs", roots, []) == "a_b.c_d"
    assert ts_module_id("x.ts", [], []) == "x"


def test_polyglot_brain_keeps_python_and_typescript_apart(polyglot_brain):
    db = polyglot_brain.db
    langs = dict(db.execute("SELECT id, language FROM nodes WHERE external = 0"))
    assert langs["report"] == "python" and langs["report.build_report"] == "python"
    assert langs["report~ts"] == "typescript" and langs["report~ts.buildReport"] == "typescript"
    assert langs["src.money"] == "typescript" and langs["src.money~js"] == "javascript"
    # tests.cart_test overlaps the Python package `tests` of apps/shop
    assert langs["tests.cart_test~ts"] == "typescript" and "tests.cart_test" not in langs
    # unresolved nodes have no language ('') and belong to no family
    family = {k: ("python" if v == "python" else "typescript") for k, v in langs.items() if v}
    for r in db.execute("SELECT source, target, type FROM edges WHERE valid_to IS NULL"):
        if r["source"] in family and r["target"] in family:
            assert family[r["source"]] == family[r["target"]], tuple(r)


def test_a_lone_carriage_return_does_not_shift_lines():
    """tree-sitter counts rows by \\n only, so a stray \\r must not start a line (review)."""
    from esworkflow.graph.lang import REGISTRY

    source = b"let s = 1;\rlet t = 2;\nfunction a() {\r  return 1;\n}\nfunction b() {}\r\n"
    pf = REGISTRY["typescript"].parse(source, "x.ts", "x")
    assert pf.error is None
    nodes = {n.id: n for n in pf.nodes}
    assert (nodes["x.a"].start_line, nodes["x.a"].end_line) == (2, 3)
    assert nodes["x.a"].text == "function a() {\r  return 1;\n}\n"
    assert (nodes["x.b"].start_line, nodes["x.b"].text) == (4, "function b() {}\r\n")
