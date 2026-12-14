"""Module ids across languages: the collision rule and resolver isolation (sprint 5 step 4)."""

from __future__ import annotations

from dataclasses import replace

import pytest

from esworkflow.graph import lang
from esworkflow.graph.index import index_files, module_id, resolve_full
from esworkflow.graph.lang.python import PythonLanguage
from esworkflow.graph.model import Node, ParsedFile, content_hash

# ---- the id rule ----------------------------------------------------------------------------


@pytest.fixture
def toy_ts(monkeypatch):
    """A stand-in for a non-Python language with the TypeScript extensions: a module node per
    file and one function per `function <name>` line."""

    class Toy:
        name = family = "toy"
        extensions = (".ts", ".tsx", ".js")
        install_hint = None

        def available(self):
            return True

        def module_id(self, rel_path, source_roots, scopes):
            base = PythonLanguage().module_id(
                rel_path[: -len(lang.extension_of(rel_path))] + ".py", source_roots, scopes
            )
            return base

        def parse(self, source, rel_path, module_id, limit_ms=None):
            text = source.decode() if isinstance(source, bytes) else source
            lines = text.splitlines(keepends=True)
            nodes = [
                Node(
                    module_id,
                    "module",
                    rel_path,
                    1,
                    max(1, len(lines)),
                    text,
                    None,
                    content_hash(text),
                )
            ]
            for number, line in enumerate(lines, start=1):
                if line.startswith("function "):
                    name = line.split()[1].split("(")[0]
                    nodes.append(
                        Node(
                            f"{module_id}.{name}",
                            "function",
                            rel_path,
                            number,
                            number,
                            line,
                            None,
                            content_hash(line),
                            module_id,
                        )
                    )
            return ParsedFile(rel_path, module_id, nodes, [], None, language="toy")

        def resolver(self):
            from esworkflow.graph.lang.python.resolve import resolve_full as python_resolve

            return python_resolve

        def is_test_file(self, path):
            return False

        def is_test_node(self, node_id, kind, path):
            return False

    toy = Toy()
    monkeypatch.setitem(lang.REGISTRY, "toy", toy)
    for ext in toy.extensions:
        monkeypatch.setitem(lang._BY_EXTENSION, ext, toy)
    return toy


def test_python_keeps_its_id_and_the_other_language_gets_a_suffix(toy_ts):
    ids = lang.assign_module_ids({"report.ts": "report", "report.py": "report"})
    assert ids == {"report.py": "report", "report.ts": "report~ts"}


def test_collision_order_between_non_python_files(toy_ts):
    ids = lang.assign_module_ids(
        {"src/money.js": "src.money", "src/money.ts": "src.money", "src/money.tsx": "src.money"}
    )
    assert ids == {
        "src/money.ts": "src.money",
        "src/money.tsx": "src.money~tsx",
        "src/money.js": "src.money~js",
    }
    # the same extension under two source roots: a counter after the extension
    ids = lang.assign_module_ids({"a/src/x.ts": "x", "b/src/x.ts": "x", "c/x.ts": "x"})
    assert sorted(ids.values()) == ["x", "x~ts", "x~ts2"] and ids["a/src/x.ts"] == "x"


def test_overlapping_namespaces_are_taken_too(toy_ts):
    # report.build (Python) and report.ts: the function `build` of report.ts would collide
    ids = lang.assign_module_ids({"report/build.py": "report.build", "report.ts": "report"})
    assert ids["report.ts"] == "report~ts"
    # report.py and report/a.ts: the module report.a would collide with a function `a`
    ids = lang.assign_module_ids({"report.py": "report", "report/a.ts": "report.a"})
    assert ids["report/a.ts"] == "report.a~ts"
    # no overlap: ids are kept
    ids = lang.assign_module_ids({"shop/models.py": "shop.models", "web/app.ts": "web.app"})
    assert ids["web/app.ts"] == "web.app"


def test_children_inherit_the_suffix_and_a_new_python_module_moves_the_id(brain, toy_ts):
    ctx = brain.ctx
    ctx.config = replace(ctx.config, languages=("python", "toy"))
    shop = brain.repo / "apps/shop"
    (shop / "report.ts").write_text("function buildReport() {}\n")
    index_files(ctx, ["apps/shop/report.ts"])
    assert module_id(ctx, "apps/shop/report.ts") == "report"
    assert (
        ctx.conn.execute("SELECT language FROM nodes WHERE id = 'report.buildReport'").fetchone()[0]
        == "toy"
    )

    (shop / "report.py").write_text("def build_report():\n    return 1\n")
    report = index_files(ctx, ["apps/shop/report.py"])  # the TS file did not change
    assert "report~ts.buildReport" in report.added and "report.buildReport" in report.deleted
    rows = {
        r["node_id"]: r["path"]
        for r in ctx.conn.execute(
            "SELECT node_id, path FROM node_versions WHERE valid_to IS NULL AND path LIKE "
            "'apps/shop/report.%'"
        )
    }
    assert rows == {
        "report": "apps/shop/report.py",
        "report.build_report": "apps/shop/report.py",
        "report~ts": "apps/shop/report.ts",
        "report~ts.buildReport": "apps/shop/report.ts",
    }
    langs = dict(ctx.conn.execute("SELECT id, language FROM nodes WHERE id LIKE 'report%'"))
    assert langs["report"] == "python" and langs["report~ts"] == "toy"


# ---- resolver isolation ---------------------------------------------------------------------


def test_python_import_of_a_typescript_only_module_is_never_linked(toy_ts):
    python = lang.REGISTRY["python"]
    pf = python.parse(b"from web.cart import add\n\ndef run():\n    add()\n", "app/run.py", "run")
    known = {
        "run": ("module", "python"),
        "run.run": ("function", "python"),
        "web.cart": ("module", "toy"),
        "web.cart.add": ("function", "toy"),
    }
    result = resolve_full([pf], known)
    targets = {e.target for e in result.edges if e.type in ("imports", "calls")}
    assert "web.cart" not in targets and "web.cart.add" not in targets
    assert targets == {"unresolved:web.cart", "unresolved:web.cart.add"}
    assert not set(result.external) & {"web.cart", "web.cart.add"}
    # edge keys stay unique per (source, target, type)
    keys = [(e.source, e.target, e.type, e.key) for e in result.edges]
    assert len(keys) == len(set(keys))


def test_each_family_sees_only_its_own_ids(toy_ts):
    seen = {}

    def spy(files, known, *, lookup_module=None):
        from esworkflow.graph.lang.python.resolve import Resolution

        seen["known"] = dict(known)
        seen["lookup"] = lookup_module("run")  # a Python module: hidden from this family
        return Resolution(edges=[])

    toy_ts.resolver = lambda: spy
    pf = ParsedFile("web/app.ts", "web.app", [], [], None, language="toy")
    known = {"run": ("module", "python"), "web.app": ("module", "toy")}
    py_file = ParsedFile("app/run.py", "run", [], [], None)
    resolve_full([pf], known, lookup_module=lambda mod: py_file)
    assert seen == {"known": {"web.app": "module"}, "lookup": None}


def test_non_python_ids_never_overlap_each_other():
    """`src/models.ts` defines `User` (`src.models.User`); `src/models/User.ts` would have the
    same id as that node, so it gets the suffix (review of step 4)."""
    ids = lang.assign_module_ids(
        {
            "src/models.ts": "src.models",
            "src/models/User.ts": "src.models.User",
            "src/money.ts": "src.money",
            "src/money/format.ts": "src.money.format",
            "src/money/format/deep.js": "src.money.format.deep",
            "src/cart/cart.ts": "src.cart.cart",
            "src/cart/index.ts": "src.cart.index",
        }
    )
    assert ids["src/models.ts"] == "src.models"
    assert ids["src/models/User.ts"] == "src.models.User~ts"
    assert ids["src/money/format.ts"] == "src.money.format~ts"
    assert ids["src/money/format/deep.js"] == "src.money.format.deep~js"
    assert ids["src/cart/cart.ts"] == "src.cart.cart"  # siblings do not overlap
    assert ids["src/cart/index.ts"] == "src.cart.index"
    # a module that sorts later but is a prefix of an earlier one is suffixed instead
    later = lang.assign_module_ids({"a/b/c.ts": "a.b.c", "a/b.js": "a.b"})
    assert later == {"a/b/c.ts": "a.b.c", "a/b.js": "a.b~js"}
