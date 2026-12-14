"""Sprint 5 step 10: every surface on the polyglot brain shows Python and TypeScript nodes with
their language (CLI, MCP tools, export, vault, search)."""

import json

import pytest
from click.testing import CliRunner

from esworkflow.cli import cli

PY = "shop.pricing.rules.apply_pricing_rules"
TS = "src.cart.cart.Cart.add"

# Retrieval eval: queries about the TypeScript fixture and the node they must find.
TS_EVALS = [
    ("format a price in cents for display", "src.money.formatPrice"),
    ("shopping cart in the browser", "src.cart.cart.Cart"),
    ("small count badge", "src.ui.Badge.Badge"),
    ("cart summary shown in the header", "src.ui.CartView.CartView"),
    ("fetch an offer from the api", "src.api.client.fetchOffer"),
]


@pytest.fixture
def surface(polyglot_brain, monkeypatch):
    pytest.importorskip("tree_sitter")
    from esworkflow.brain import refresh

    monkeypatch.chdir(polyglot_brain.repo)
    monkeypatch.setenv("ES_PROVIDER", "claude")
    monkeypatch.delenv("ES_SESSION_ID", raising=False)
    refresh(polyglot_brain.ctx)
    return polyglot_brain


def test_cli_commands(surface):
    runner = CliRunner()
    status = runner.invoke(cli, ["status", "--json"])
    assert status.exit_code == 0, status.output
    languages = json.loads(status.output)["languages"]
    assert {"python", "typescript", "javascript"} <= set(languages)
    assert all(v["files"] > 0 and v["nodes"] > 0 for v in languages.values())
    text = runner.invoke(cli, ["status"]).output
    assert "languages: " in text and "typescript" in text
    for args in (["why", TS], ["why", PY], ["impact", TS], ["history", TS]):
        out = runner.invoke(cli, args)
        assert out.exit_code == 0 and "Traceback" not in out.output, (args, out.output)
        assert args[1] in out.output
    why = runner.invoke(cli, ["why", TS]).output
    assert "typescript" in why
    index = runner.invoke(cli, ["index"])
    assert index.exit_code == 0 and "typescript:" in index.output and "python:" in index.output


def test_mcp_tools_return_nodes_with_their_language(surface):
    from esworkflow.mcp import tools

    found = tools.call("locate", query="format a price in cents", k=8)
    by_id = {r["node_id"]: r for r in found["results"]}
    assert by_id["src.money.formatPrice"]["language"] == "typescript"
    cards = tools.call("node_card", target=TS)["cards"]
    assert cards[0]["language"] == "typescript" and "typescript" in cards[0]["text"]
    assert tools.call("node_card", target=PY)["cards"][0]["language"] == "python"
    affected = tools.call("impact", target=TS, hops=1)["affected"]
    languages = {a["node_id"]: a.get("language") for a in affected}
    assert languages["src.cart.cart.Cart.total"] == "typescript"
    assert languages["src.api.offers.bestOffer"] == "javascript"  # offers.mjs
    versions = tools.call("history", target=TS)["versions"]
    assert versions and all(v.get("language") == "typescript" for v in versions if "node_id" in v)
    packet = tools.call("review_start")
    assert "error" not in packet, packet
    submitted = tools.call("review_submit", items=[], tests_run=[], skipped=[], mistakes=[])
    assert "error" not in submitted or "changed" in submitted["error"], submitted


def test_export_nodes_carry_language_and_source_kind(surface, tmp_path):
    from esworkflow.graph.export import export_graph

    export_graph(surface.ctx, tmp_path / "graph.json")
    nodes = {n["id"]: n for n in json.loads((tmp_path / "graph.json").read_text())["nodes"]}
    assert nodes[PY]["language"] == "python" and nodes[PY]["source_kind"] is None
    assert nodes["src.cart.total.Priced"]["source_kind"] == "interface"
    assert nodes["src.cart.total.Priced"]["kind"] == "class"  # nothing renamed
    assert nodes["src.ui.Badge.Badge"]["language"] == "javascript"
    assert nodes["npm:vitest"]["language"] == "typescript"


def test_vault_notes_carry_language(surface):
    from esworkflow.vault import frontmatter
    from esworkflow.vault.files import vault_dir
    from esworkflow.vault.skeleton import COMPONENTS, SYMBOLS

    vault = vault_dir(surface.ctx)
    languages = {}
    for note in vault.rglob("*.md"):
        meta = frontmatter.split(note.read_text())[0] if note.stat().st_size else {}
        if isinstance(meta, dict) and meta.get("generated_by") == "es-skeleton":
            languages[note.relative_to(vault).as_posix()] = meta.get("language")
    assert languages[f"{COMPONENTS}/src.cart.md"] == "typescript"
    assert languages[f"{COMPONENTS}/shop.pricing.md"] == "python"
    symbol = vault / f"{SYMBOLS}/{TS}.md"
    assert symbol.exists()  # a method with several callers is among the chosen symbols
    if symbol.exists():
        body = symbol.read_text()
        assert "```typescript\nadd(cents: number): void\n```" in body


def test_chunks_start_with_the_language(surface):
    rows = surface.db.execute(
        "SELECT ref_id, text FROM chunks WHERE kind = 'code' AND part = 0"
    ).fetchall()
    texts = {r["ref_id"]: r["text"] for r in rows}
    assert texts[TS].startswith(f"typescript # {TS}\n")
    assert texts[PY].startswith(f"python # {PY}\n")


@pytest.mark.parametrize(("query", "expected"), TS_EVALS)
def test_typescript_retrieval_by_keyword_alone(surface, query, expected):
    from esworkflow.search.hybrid import locate

    hits = locate(surface.ctx, query, k=8)
    assert expected in [h.node_id for h in hits], [h.node_id for h in hits]


def test_report_has_hook_latency_per_language(surface):
    from esworkflow.hooks.main import run

    payload = {
        "session_id": "lat-1",
        "cwd": str(surface.repo),
        "tool_name": "Edit",
        "tool_input": {
            "file_path": str(surface.repo / "apps/shop-web/src/cart/base.ts"),
            "old_string": "items",
            "new_string": "items",
        },
    }
    run(["claude", "pre-edit"], json.dumps(payload))
    payload["tool_input"]["file_path"] = str(surface.repo / "apps/shop/shop/utils.py")
    run(["claude", "pre-edit"], json.dumps(payload))
    langs = {
        r[0] for r in surface.db.execute("SELECT language FROM hook_log WHERE session_id = 'lat-1'")
    }
    assert langs == {"typescript", "python"}
    out = CliRunner().invoke(cli, ["report", "--weeks", "1"])
    assert out.exit_code == 0, out.output
    assert "latency pre-edit typescript" in out.output
    assert "latency pre-edit python" in out.output
