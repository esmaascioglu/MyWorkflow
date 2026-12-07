import os

from click.testing import CliRunner

from esworkflow.cards.cache import get as card
from esworkflow.cli import cli
from esworkflow.graph import query
from esworkflow.graph.index import index_files
from esworkflow.vault import frontmatter, stale, sync

APR = "shop.pricing.rules.apply_pricing_rules"
RULES = "apps/shop/shop/pricing/rules.py"


def note_with_hash(brain, hash_value):
    text = (
        "---\n"
        "doc_id: floor-note\n"
        f"anchors: {{node_ids: [{APR}], node_hashes: {{{APR}: '{hash_value}'}}}}\n"
        "contract: {invariants: ['price stays above the floor']}\n"
        "---\n- Rounding happens last [inferred] ^c-001\n"
    )
    path = brain.repo / ".es/vault/20-Data/floor.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    sync.sync_vault(brain.ctx)
    return path


def change_function(brain):
    path = brain.repo / RULES
    path.write_text(
        path.read_text().replace(
            "price = region_adj(price, region)", "price = region_adj(price, region) * 1"
        )
    )
    return index_files(brain.ctx, [RULES])


def test_changed_node_makes_note_stale_and_card_marks_it(brain):
    note_with_hash(brain, query.node(brain.ctx, APR)["content_hash"])
    assert stale.detect_stale(brain.ctx).became_stale == []
    assert "(stale)" not in card(brain.ctx, APR).text
    change_function(brain)  # the index runs stale detection itself
    row = brain.db.execute("SELECT status FROM docs WHERE doc_id = 'floor-note'").fetchone()
    assert row[0] == "stale"
    text = card(brain.ctx, APR).text
    assert "price stays above the floor (floor) (stale)" in text
    notes = stale.stale_notes(brain.ctx)
    assert notes[0].path == "20-Data/floor.md" and notes[0].changed == [APR]


def test_verify_clears_the_state(brain, monkeypatch):
    path = note_with_hash(brain, query.node(brain.ctx, APR)["content_hash"])
    change_function(brain)
    monkeypatch.chdir(brain.repo)
    out = CliRunner().invoke(cli, ["mem", "stale"])
    assert "20-Data/floor.md: changed: " + APR in out.output and "es mem verify" in out.output
    os.utime(path, (path.stat().st_atime, path.stat().st_mtime - 5))
    out = CliRunner().invoke(cli, ["mem", "verify", "20-Data/floor.md"])
    assert out.exit_code == 0, out.output
    fm, body = frontmatter.parse_strict(path.read_text())
    assert fm["anchors"]["node_hashes"][APR] == query.node(brain.ctx, APR)["content_hash"]
    assert fm["knowledge"]["last_verified"] and "^c-001" in body
    assert brain.db.execute("SELECT status FROM docs WHERE doc_id = 'floor-note'").fetchone()[
        0
    ] == ("current")
    assert "(stale)" not in card(brain.ctx, APR).text
    assert CliRunner().invoke(cli, ["mem", "stale"]).output.strip() == "no stale notes"


def test_deleted_node_makes_note_stale(brain):
    note_with_hash(brain, query.node(brain.ctx, APR)["content_hash"])
    path = brain.repo / RULES
    text = path.read_text()
    start, end = text.index("def apply_pricing_rules("), text.index("def region_adj(")
    path.write_text(text[:start] + text[end:])
    index_files(brain.ctx, [RULES])
    assert stale.stale_notes(brain.ctx)[0].missing == [APR]


def test_skeleton_notes_are_never_stale(brain):
    change_function(brain)
    assert (
        brain.db.execute(
            "SELECT count(*) FROM docs WHERE generated_by = 'es-skeleton' AND status = 'stale'"
        ).fetchone()[0]
        == 0
    )


def test_vector_signal_off_by_default(brain):
    assert stale.possibly_outdated(brain.ctx) == []
