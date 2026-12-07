from esworkflow.brain import refresh
from esworkflow.embed.chunks import split_text
from esworkflow.guard.flags import set_flag
from esworkflow.search.fts import fts_query, query_terms, rebuild_chunks, search
from esworkflow.vault import frontmatter, skeleton


def vault(brain):
    return brain.repo / ".es" / "vault"


def test_skeleton_layout(brain):
    root = vault(brain)
    assert (root / "00-Home.md").is_file()
    for folder in ("10-Components", "15-Symbols", "90-Sessions", "95-Memory", "_graph"):
        assert (root / folder).is_dir()
    assert (root / "_graph" / "graph.json").is_file()
    assert (root / "10-Components" / "shop.pricing.md").is_file()
    home = (root / "00-Home.md").read_text()
    assert "[[10-Components/shop.pricing.md|shop.pricing]]" in home


def test_symbol_notes_for_top_symbols(brain):
    note = vault(brain) / "15-Symbols" / "shop.pricing.rules.apply_pricing_rules.md"
    assert note.is_file()
    meta, body = frontmatter.split(note.read_text())
    assert meta["type"] == "symbol"
    assert meta["generated_by"] == "es-skeleton"
    assert meta["anchors"]["node_ids"] == ["shop.pricing.rules.apply_pricing_rules"]
    assert meta["anchors"]["node_hashes"]["shop.pricing.rules.apply_pricing_rules"].startswith(
        "sha1:"
    )
    assert meta["doc_id"] == skeleton.doc_id_for("symbol", "shop.pricing.rules.apply_pricing_rules")
    assert "def apply_pricing_rules(price, segment, region):" in body
    assert "## Called by" in body and "shop.api.routes.get_offer" in body
    assert "## Tested by" in body and "tests.pricing.test_rules.test_floor" in body
    row = brain.db.execute("SELECT * FROM docs WHERE doc_id = ?", (meta["doc_id"],)).fetchone()
    assert row["generated_by"] == "es-skeleton" and row["generated_hash"].startswith("sha1:")


def test_component_note(brain):
    text = (vault(brain) / "10-Components" / "shop.pricing.md").read_text()
    meta, body = frontmatter.split(text)
    assert meta["type"] == "component"
    assert "`shop.pricing.rules`" in body
    assert "[[10-Components/shop.md|shop]]" in body  # imports shop.utils / shop.models
    assert "[[10-Components/shop.api.md|shop.api]]" in body  # imported by
    assert "external: decimal, math" in body


def test_flagged_node_gets_a_note(brain):
    set_flag(brain.ctx, "shop.utils.load_plugin", "orange", "loads code", "cli")
    refresh(brain.ctx)
    note = vault(brain) / "15-Symbols" / "shop.utils.load_plugin.md"
    assert note.is_file()
    assert "Flag: orange (loads code)" in note.read_text()


def test_edited_note_is_not_overwritten(brain):
    note = vault(brain) / "15-Symbols" / "shop.utils.clamp.md"
    note.write_text(note.read_text() + "\nMy own remark.\n")
    edited = note.read_text()
    report = skeleton.write_skeleton(brain.ctx)
    assert "15-Symbols/shop.utils.clamp.md" in report.kept_edited
    assert note.read_text() == edited
    second = skeleton.write_skeleton(brain.ctx)
    assert second.written == []


def test_second_run_writes_nothing(brain):
    report = skeleton.write_skeleton(brain.ctx)
    assert report.written == [] and report.unchanged


def test_search_finds_pricing_floor(brain):
    hits = search(brain.ctx, "offer price floor")
    top = [h.node_id for h in hits[:3]]
    assert {"shop.pricing.rules._segment_floor", "shop.pricing.rules.apply_pricing_rules"} & set(
        top
    )
    assert len({h.node_id for h in hits if h.node_id}) == len([h for h in hits if h.node_id])


def test_search_with_punctuation_only(brain):
    assert search(brain.ctx, "!!! ... ???") == []
    assert search(brain.ctx, "") == []


def test_search_kinds(brain):
    hits = search(brain.ctx, "clamp", kinds=["note"])
    assert hits and all(h.kind == "note" for h in hits)


def test_query_terms():
    assert query_terms("apply_pricing_rules PriceModel") == [
        "apply_pricing_rules",
        "apply",
        "pricing",
        "rules",
        "pricemodel",
        "price",
        "model",
    ]
    assert fts_query("a-b") == '"a" OR "b"'


def test_chunks_are_replaced_only_when_changed(brain):
    report = rebuild_chunks(brain.ctx)
    assert report.inserted == 0 and report.updated == 0 and report.unchanged > 0


def test_split_text_with_overlap():
    lines = [f"line {i} " + "x" * 60 + "\n" for i in range(100)]
    text = "".join(lines)
    parts = split_text(text)
    assert len(parts) > 1
    assert parts[0].startswith("line 0 ") and parts[-1].endswith(lines[-1])
    first_lines = parts[0].splitlines(keepends=True)
    second_lines = parts[1].splitlines(keepends=True)
    assert second_lines[0] in first_lines  # the second part repeats the end of the first
    assert split_text("short") == ["short"]
