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
    "src.hooks.pick": "Pick a value from a new cart.",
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


def test_graph_equals_the_hand_written_file(shop_web_brain):
    """Every expected node and edge, and no other: zero wrong and zero missing edges."""
    expected = EXPECTED.read_text(encoding="utf-8").splitlines()
    actual = snapshot_text(shop_web_brain.ctx).splitlines()
    missing = sorted(set(expected) - set(actual))
    extra = sorted(set(actual) - set(expected))
    assert actual == expected, f"missing: {missing}\nextra: {extra}"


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


# ---- step 7: the resolver ------------------------------------------------------------------


def _edges(brain, source: str, edge_type: str = "calls") -> list[str]:
    return sorted(
        r["target"]
        for r in brain.db.execute(
            "SELECT target FROM edges WHERE valid_to IS NULL AND source = ? AND type = ?",
            (source, edge_type),
        )
    )


def test_the_listed_cases_are_linked(shop_web_brain):
    b = shop_web_brain
    # .js specifier -> .ts file
    assert "src.cart.total" in _edges(b, "src.api.offers", "imports")
    assert "src.cart.total.cartTotal" in _edges(b, "src.api.offers.bestOffer")
    # re-export chain: src/index.ts -> export * -> src/cart/index.ts -> export { Cart } from
    assert "src.cart.cart.Cart" in _edges(b, "tests.__tests__.money_spec")
    # export { formatPrice as price } from './money'
    assert _edges(b, "tests.__tests__.money_spec").count("src.money.formatPrice") == 2
    # this.add(), super.reset(), this.#log()
    assert "src.cart.cart.Cart.add" in _edges(b, "src.cart.cart.Cart.total")
    assert "src.cart.base.BaseCart.reset" in _edges(b, "src.cart.cart.Cart.total")
    assert "src.cart.cart.Cart.#log" in _edges(b, "src.cart.cart.Cart.add")
    # the inst call: const cart = new Cart(); cart.add(...)
    assert "src.cart.cart.Cart.add" in _edges(b, "src.api.offers.bestOffer")
    # JSX components, in TSX and in JSX
    assert _edges(b, "src.ui.CartView.CartView") == ["src.ui.Badge.Badge"]
    assert "src.ui.CartView.CartView" in _edges(b, "tests.__tests__.money_spec")
    # CommonJS destructuring: const { formatPrice } = require('../money')
    assert _edges(b, "src.api.client.fetchOffer") == ["src.money.formatPrice"]
    # extends and implements
    assert _edges(b, "src.cart.cart.Cart", "inherits") == ["src.cart.base.BaseCart"]
    assert _edges(b, "src.cart.cart.Cart", "references") == ["src.cart.total.Priced"]


def test_what_is_not_linked(shop_web_brain):
    b = shop_web_brain
    # `label` is provided by two `export *` sources of src/cart/index.ts: ambiguous
    assert "unresolved:label" in _edges(b, "src.api.offers.bestOffer")
    # packages and globals are externals, never internal guesses
    assert "npm:vitest.describe" in _edges(b, "tests.cart_test")
    assert _edges(b, "src.cart.cart.Cart.#log") == ["js:console.log"]
    kinds = dict(b.db.execute("SELECT id, kind FROM nodes WHERE external = 1"))
    assert kinds["npm:vitest"] == "module" and kinds["npm:vitest.describe"] == "function"
    langs = dict(b.db.execute("SELECT id, language FROM nodes WHERE external = 1"))
    assert langs["npm:vitest"] == "typescript"
    # `import type` gives no edge
    assert _edges(b, "src.cart.cart", "imports") == ["src.cart.base", "src.cart.total"]


def test_an_edit_re_resolves_the_importers(shop_web_brain):
    """Renaming an export breaks the importer's edge; restoring it brings the edge back."""
    from esworkflow.graph.index import index_files

    b = shop_web_brain
    path = b.repo / "apps/shop-web/src/cart/total.ts"
    original = path.read_text()
    path.write_text(original.replace("export const cartTotal", "export const sumTotal"))
    index_files(b.ctx, ["apps/shop-web/src/cart/total.ts"])
    assert "src.cart.total.cartTotal" not in _edges(b, "src.api.offers.bestOffer")
    assert "unresolved:cartTotal" in _edges(b, "src.api.offers.bestOffer")
    path.write_text(original)
    index_files(b.ctx, ["apps/shop-web/src/cart/total.ts"])
    assert "src.cart.total.cartTotal" in _edges(b, "src.api.offers.bestOffer")


def test_language_stats(shop_web_brain):
    from esworkflow.graph.index import language_stats

    stats = language_stats(shop_web_brain.ctx)
    assert set(stats) == {"typescript", "javascript"}
    assert stats["javascript"]["files"] == 5 and stats["typescript"]["files"] == 10
    ts = stats["typescript"]
    assert ts["internal"] + ts["external"] + ts["unresolved"] > 0


def test_resolution_rule_one_order():
    from esworkflow.graph.lang.typescript.resolve import candidate_paths, relative_base

    assert relative_base("src/api/client.js", "../money") == "src/money"
    assert relative_base("a.ts", "../outside") is None
    assert candidate_paths("src/cart/total.js")[:3] == [
        "src/cart/total.js",
        "src/cart/total.ts",
        "src/cart/total.tsx",
    ]
    paths = candidate_paths("src/money")
    assert paths[:2] == ["src/money.ts", "src/money.mts"]
    assert paths[-1] == "src/money/index.cjs"


def test_tsconfig_jsonc_and_patterns(tmp_path):
    from esworkflow.graph.lang.typescript.tsconfig import Configs, strip_jsonc

    text = '{\n // c\n "a": "x // not a comment", /* b */ "l": [1, 2,],\n}'
    import json

    assert json.loads(strip_jsonc(text)) == {"a": "x // not a comment", "l": [1, 2]}
    (tmp_path / "web").mkdir()
    (tmp_path / "web/tsconfig.json").write_text(
        '{"extends": "./base.json", "compilerOptions": {"baseUrl": ".", '
        '"paths": {"@x/*": ["src/*", "lib/*"], "@x/core": ["core/index"], "y": ["y/main"]}}}'
    )
    configs = Configs(tmp_path, ("web",))
    assert configs.aliases("web/src/a.ts", "@x/cart") == ["web/src/cart", "web/lib/cart"]
    assert configs.aliases("web/src/a.ts", "@x/core") == ["web/core/index"]
    assert configs.aliases("web/src/a.ts", "react") is None
    assert configs.aliases("web/src/a.ts", "./y") is None
    assert configs.governing("web/src/deep/a.ts").extends
    assert Configs(tmp_path, ("web",), follow=False).aliases("web/a.ts", "y") == []


# ---- step 8: path aliases ------------------------------------------------------------------


def test_path_aliases_resolve(shop_web_brain):
    b = shop_web_brain
    assert _edges(b, "src.ui.CartView", "imports") == ["src.cart.index", "src.ui.Badge"]
    assert "src.cart.cart" in _edges(b, "tests.cart_test", "imports")
    assert "src.cart.cart.Cart.add" in _edges(b, "tests.cart_test")
    from esworkflow.graph.query import tests_for

    assert tests_for(b.ctx, "src.cart.cart.Cart.add") == [
        "tests.cart_test",
        "tests.cart_test.filled",
    ]


def _set_aliases(brain, value: bool) -> None:
    from esworkflow import config as cfg

    path = brain.ctx.brain / "config.toml"
    text = path.read_text().split("\n[typescript]\n")[0].rstrip("\n")
    path.write_text(f"{text}\n\n[typescript]\npath_aliases = {str(value).lower()}\n")
    brain.ctx.config = cfg.load_file(path)
    assert brain.ctx.config.path_aliases is value


def test_path_aliases_off_then_on(shop_web_brain):
    from esworkflow.graph.index import full_index

    b = shop_web_brain
    _set_aliases(b, False)
    full_index(b.ctx)
    assert "unresolved:@shop/cart" in _edges(b, "src.ui.CartView", "imports")
    assert "unresolved:Cart" in _edges(b, "tests.cart_test")
    _set_aliases(b, True)
    full_index(b.ctx)
    assert "src.cart.index" in _edges(b, "src.ui.CartView", "imports")
    assert "src.cart.cart.Cart" in _edges(b, "tests.cart_test")


def test_a_config_change_re_resolves_the_files_it_governs(shop_web_brain):
    from esworkflow.graph.index import full_index, index_files

    b = shop_web_brain
    config = b.repo / "apps/shop-web/tsconfig.json"
    original = config.read_text()
    config.write_text(original.replace('"@shop/*"', '"@store/*"'))
    # a hook (an edit of another file) does not read the change into other files
    index_files(b.ctx, ["apps/shop-web/src/money.ts"], session_id="s1")
    assert "src.cart.index" in _edges(b, "src.ui.CartView", "imports")
    report = full_index(b.ctx)
    assert report.files_parsed == 0  # resolved again, not parsed again
    assert _edges(b, "src.ui.CartView", "imports") == ["npm:@shop/cart", "src.ui.Badge"]
    config.write_text(original)
    full_index(b.ctx)
    assert "src.cart.index" in _edges(b, "src.ui.CartView", "imports")


def test_extends_is_reported_once_and_does_not_raise(shop_web_brain):
    from esworkflow.graph.index import full_index

    b = shop_web_brain
    extra = b.repo / "apps/shop-web/tests/tsconfig.json"
    extra.write_text('{ "extends": "../tsconfig.json", // JSONC\n }')
    broken = b.repo / "apps/shop-web/src/api/jsconfig.json"
    broken.write_text("{ not json")
    try:
        report = full_index(b.ctx)
        notes = [n for n in report.notes if "tsconfig" in n or "jsconfig" in n]
        assert len([n for n in notes if "extends" in n]) == 1
        assert any("src/api/jsconfig.json: not read" in n for n in notes)
        # the nearer config has no paths: the alias of the parent config does not apply
        assert "npm:@shop/cart/cart" in _edges(b, "tests.cart_test", "imports")
    finally:
        extra.unlink()
        broken.unlink()
    full_index(b.ctx)
    assert "src.cart.cart" in _edges(b, "tests.cart_test", "imports")


def test_a_parse_error_inside_a_type_is_no_syntax_error(shop_web_brain):
    """The grammar rejects a generic call signature on the line after another member of an
    object type (`src/hooks.ts`); the error stays inside the type, so the file's definitions
    and calls are kept and no syntax error is reported."""
    db = shop_web_brain.db
    row = db.execute("SELECT error FROM files WHERE path = 'apps/shop-web/src/hooks.ts'").fetchone()
    assert row["error"] is None
    calls = {
        r[0]
        for r in db.execute(
            "SELECT target FROM edges WHERE valid_to IS NULL AND source = 'src.hooks.pick'"
        )
    }
    assert "src.cart.cart.Cart" in calls


def test_definitions_inside_callbacks_are_left_out(shop_web_brain):
    """Two `it()` callbacks each define `count`: neither becomes a node (they would collide
    under the module's name), and their calls belong to the test module. A top-level helper
    is a node."""
    db = shop_web_brain.db
    ids = {r[0] for r in db.execute("SELECT id FROM nodes WHERE id LIKE 'tests.cart_test%'")}
    assert ids == {"tests.cart_test", "tests.cart_test.filled"}


def test_a_module_const_alias_resolves_to_its_function(shop_web_brain):
    """`export const choose = pick as typeof pick`: a call of `choose` is a call of `pick`."""
    calls = {
        r[0]
        for r in shop_web_brain.db.execute(
            "SELECT target FROM edges WHERE valid_to IS NULL AND source = 'tests.cart_test' "
            "AND type = 'calls'"
        )
    }
    assert "src.hooks.pick" in calls and "unresolved:choose" not in calls
