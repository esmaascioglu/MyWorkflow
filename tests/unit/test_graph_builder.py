"""Graph assertions of sprint 1 step 5, one per construct of the fixture."""

from pathlib import Path

import pytest

from esworkflow.graph.lang.python.builder import module_id_for, parse_file, parse_source
from esworkflow.graph.lang.python.resolve import resolve_full

ROOT = Path(__file__).resolve().parents[1] / "fixtures" / "sample_repo"
SRC = Path(__file__).resolve().parents[2] / "src" / "esworkflow"


@pytest.fixture(scope="module")
def graph():
    parsed = []
    for file in sorted((ROOT / "apps" / "shop").rglob("*.py")):
        rel = file.relative_to(ROOT).as_posix()
        parsed.append(parse_file(file, rel, module_id_for(rel, ["apps/shop"])))
    nodes = {n.id: n for p in parsed for n in p.nodes}
    res = resolve_full(parsed, set(nodes))
    return nodes, res


def edges(res, source=None, target=None, type_=None):
    return [
        e
        for e in res.edges
        if (source is None or e.source == source)
        and (target is None or e.target == target)
        and (type_ is None or e.type == type_)
    ]


R = "shop.pricing.rules."
M = "shop.pricing.model."


def test_module_ids():
    assert module_id_for("apps/shop/shop/pricing/rules.py", ["apps/shop"]) == R[:-1]
    assert module_id_for("apps/shop/shop/pricing/__init__.py", ["apps/shop"]) == "shop.pricing"
    assert module_id_for("svc/x/y.py", ["apps/shop"], ["svc"]) == "x.y"
    assert module_id_for("a/b.py", ["."]) == "a.b"


def test_node_kinds(graph):
    nodes, _ = graph
    assert nodes["shop.pricing.rules"].kind == "module"
    assert nodes[M + "PriceModel"].kind == "class"
    assert nodes[M + "PriceModel.predict"].kind == "method"
    assert nodes[R + "apply_pricing_rules"].kind == "function"
    assert nodes["shop.api.routes.get_offer"].doc == "Return the offer for one item."


def test_import_alias_and_call(graph):
    _, res = graph
    assert edges(res, R[:-1], "shop.utils", "imports")
    assert edges(res, R + "apply_pricing_rules", "shop.utils.clamp", "calls")


def test_from_import(graph):
    _, res = graph
    assert edges(res, "shop.api.routes", "shop.models", "imports")
    assert edges(res, "shop.api.routes.get_offer", "shop.models.Item", "calls")
    assert edges(res, "shop.api.routes.get_offer", "shop.models.Offer", "calls")


def test_relative_imports(graph):
    _, res = graph
    assert edges(res, M[:-1], R[:-1], "imports")  # from . import rules
    assert edges(res, M[:-1], "shop.models", "imports")  # from ..models import Offer
    assert edges(res, M + "PriceModel.predict", R + "region_adj", "calls")
    assert edges(res, M + "PriceModel.predict", "shop.models.Offer", "calls")


def test_inheritance(graph):
    _, res = graph
    assert edges(res, M + "PriceModel", M + "BaseModel", "inherits")


def test_self_method_call(graph):
    _, res = graph
    assert edges(res, M + "PriceModel.predict", M + "PriceModel._features", "calls")


def test_super_call(graph):
    _, res = graph
    assert edges(res, M + "PriceModel.__init__", M + "BaseModel.__init__", "calls")


def test_parallel_edges_have_keys(graph):
    _, res = graph
    found = edges(res, R + "apply_pricing_rules", "shop.utils.clamp", "calls")
    assert [e.key for e in found] == [0, 1]
    assert found[0].line < found[1].line


def test_nested_function(graph):
    nodes, res = graph
    nested = R + "apply_pricing_rules._round"
    assert nodes[nested].kind == "function"
    assert edges(res, R + "apply_pricing_rules", nested, "contains")
    assert edges(res, R + "apply_pricing_rules", nested, "calls")


def test_callback_reference(graph):
    _, res = graph
    assert edges(res, R + "adjust_all", R + "region_adj", "references")
    assert not edges(res, R + "adjust_all", R + "region_adj", "calls")


def test_decorator_reference(graph):
    _, res = graph
    assert edges(res, "shop.api.routes.get_offer", "shop.utils.traced", "references")


def test_dynamic_call_is_unresolved(graph):
    _, res = graph
    found = edges(res, "shop.utils.load_plugin", type_="calls")
    assert any(e.target.startswith("unresolved:getattr(") for e in found)


def test_external_calls(graph):
    nodes, res = graph
    assert res.external["math.floor"] == "function"
    assert res.external["decimal.Decimal"] == "function"
    assert res.external["math"] == "module"
    assert "math.floor" not in nodes
    assert edges(res, R + "apply_pricing_rules", "math.floor", "calls")


def test_local_variable_type_inference(graph):
    _, res = graph
    assert edges(res, "shop.api.routes.get_offer", M + "PriceModel.predict", "calls")
    assert edges(res, "shop.api.routes.get_offer", M + "PriceModel", "calls")


def test_module_constant_reference(graph):
    _, res = graph
    assert edges(res, R + "_segment_floor", R[:-1], "references")


def test_tests_call_project_functions(graph):
    _, res = graph
    assert edges(res, "tests.pricing.test_rules.test_floor", R + "apply_pricing_rules", "calls")
    assert edges(res, "tests.api.test_routes.test_get_offer", "shop.api.routes.get_offer")


def test_get_offer_calls_rules(graph):
    _, res = graph
    assert edges(res, "shop.api.routes.get_offer", R + "apply_pricing_rules", "calls")


def test_node_text_and_lines(graph):
    nodes, _ = graph
    get_offer = nodes["shop.api.routes.get_offer"]
    assert get_offer.text.startswith("@traced\ndef get_offer(")
    assert get_offer.start_line == 9
    module = nodes["shop.api.routes"]
    assert "def get_offer" not in module.text and "from shop.models import" in module.text
    assert get_offer.content_hash.startswith("sha1:") and len(get_offer.content_hash) == 45


def test_syntax_error_is_reported():
    pf = parse_source("def broken(:\n    pass\n", "x/broken.py", "x.broken")
    assert pf.error and "SyntaxError" in pf.error
    assert pf.nodes == []
    assert resolve_full([pf], set()).edges == []


def test_id_collisions_keep_the_last_definition():
    src = "def f():\n    return 1\n\n\ndef f():\n    return 2\n"
    pf = parse_source(src, "m.py", "m")
    assert pf.collisions == 1
    f = [n for n in pf.nodes if n.id == "m.f"]
    assert len(f) == 1 and "return 2" in f[0].text


def test_parameters_shadow_module_names():
    src = "def helper():\n    pass\n\n\ndef run(helper):\n    helper()\n"
    pf = parse_source(src, "m.py", "m")
    res = resolve_full([pf], {n.id for n in pf.nodes})
    calls = [e.target for e in res.edges if e.type == "calls"]
    assert calls == ["unresolved:helper"]


def test_reexport_through_package_init():
    pkg = parse_source("from .impl import work\n", "p/__init__.py", "p")
    impl = parse_source("def work():\n    pass\n", "p/impl.py", "p.impl")
    user = parse_source("from p import work\n\n\ndef go():\n    work()\n", "u.py", "u")
    files = [pkg, impl, user]
    res = resolve_full(files, {n.id for f in files for n in f.nodes})
    assert ("u.go", "p.impl.work") in {(e.source, e.target) for e in res.edges}


def test_graph_code_never_imports_or_executes():
    for file in (SRC / "graph").rglob("*.py"):
        text = file.read_text()
        for word in ("exec(", "eval(", "__import__", "import_module"):
            assert word not in text, f"{word} used in {file}"
        if file.name == "treesitter.py":
            # only `find_spec`, to see whether our own optional extra is installed
            lines = [line.strip() for line in text.splitlines() if "importlib" in line]
            assert lines == [
                "from importlib.util import find_spec  # checks that our own optional extra "
                "is installed"
            ]
        else:
            assert "importlib" not in text, f"importlib used in {file}"


def test_source_text_with_unicode_and_form_feed():
    src = 'x = "ü"; f = lambda: 0\n\x0c\ndef g():\n    return h["é"](1)\n'
    pf = parse_source(src, "m.py", "m")
    g = next(n for n in pf.nodes if n.id == "m.g")
    assert g.start_line == 3 and g.text.startswith("def g():")
    res = resolve_full([pf], {n.id for n in pf.nodes})
    assert 'unresolved:h["é"]' in {e.target for e in res.edges}


def test_future_import_is_not_a_dependency():
    pf = parse_source("from __future__ import annotations\nimport os\n", "m.py", "m")
    res = resolve_full([pf], {n.id for n in pf.nodes})
    assert [e.target for e in res.edges if e.type == "imports"] == ["os"]


def test_large_file_parses_in_linear_time():
    # Regression: ast.get_source_segment re-split the whole file for every reference, which
    # made a 66-file project take 31 s. One file with 4,000 calls must parse quickly.
    import time

    body = "".join(f"    helper_{i % 50}(value).attr_{i}(x)\n" for i in range(4000))
    src = "def run(value, x):\n" + body
    start = time.perf_counter()
    pf = parse_source(src, "big.py", "big")
    assert time.perf_counter() - start < 3.0
    assert len(pf.raw_refs) >= 8000
