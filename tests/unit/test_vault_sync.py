import json

from esworkflow import sessions
from esworkflow.cards.cache import get as card
from esworkflow.guard import gates
from esworkflow.guard.flags import list_flags
from esworkflow.review import review
from esworkflow.vault import sync
from esworkflow.vault.files import changed_files

APR = "shop.pricing.rules.apply_pricing_rules"
NOTE = """---
doc_id: pricing-floor
type: symbol
anchors:
  node_ids: [shop.pricing.rules.apply_pricing_rules, shop.nope.missing]
  node_hashes: {}
summary: "Final offer price after floors and region"
contract:
  invariants: ["price never drops below the segment floor"]
relations:
  - {type: reads, target: SEGMENT_FLOORS}
facets: {config: PRICING_MARGIN_PCT}
quality: {gaps: ["no test for region us"]}
team_owner: pricing
---
# Pricing floor

- Floors come from SEGMENT_FLOORS [verified] ^c-001
- Rounding happens last [inferred] ^c-002
- Is the floor per region or per state? [question] ^c-003
- not a claim line
"""


def write(brain, rel, text):
    path = brain.repo / ".es" / "vault" / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def test_hand_written_note_reaches_the_card(brain):
    write(brain, "20-Data/pricing.md", NOTE)
    report = sync.sync_vault(brain.ctx)
    assert "20-Data/pricing.md" in report.synced and report.claims == 3
    assert any("shop.nope.missing" in w for w in report.warnings)
    text = card(brain.ctx, APR).text
    assert "invariants: price never drops below the segment floor (pricing)" in text
    assert "depends: reads SEGMENT_FLOORS; configured_by PRICING_MARGIN_PCT" in text
    assert "open: Is the floor per region or per state?" in text
    assert "  gap: no test for region us" in text
    assert "does: Final offer price after floors and region" in text
    row = brain.db.execute("SELECT * FROM docs WHERE doc_id = 'pricing-floor'").fetchone()
    assert json.loads(row["frontmatter"])["team_owner"] == "pricing"
    assert json.loads(row["node_ids"]) == [APR]
    labels = sorted(r[0] for r in brain.db.execute("SELECT label FROM claims"))
    assert labels == ["inferred", "question", "verified"]
    assert brain.db.execute("SELECT count(*) FROM chunks WHERE kind = 'claim'").fetchone()[0] == 3


def test_edit_and_resync_updates_the_card(brain):
    path = write(brain, "20-Data/pricing.md", NOTE)
    sync.sync_vault(brain.ctx)
    import os

    path.write_text(
        NOTE.replace("segment floor", "floor of the segment").replace(
            "- Is the floor per region or per state? [question] ^c-003\n", ""
        )
    )
    os.utime(path, (path.stat().st_atime + 5, path.stat().st_mtime + 5))
    sync.sync_vault(brain.ctx)
    text = card(brain.ctx, APR).text
    assert "price never drops below the floor of the segment" in text and "open:" not in text
    assert brain.db.execute("SELECT count(*) FROM claims").fetchone()[0] == 2
    assert sync.sync_vault(brain.ctx).synced == []  # unchanged mtime: skipped


def test_invalid_yaml_and_no_frontmatter_are_reported(brain):
    write(brain, "a.md", "---\nanchors: [unclosed\n---\nbody\n")
    write(brain, "b.md", "no frontmatter here\n")
    report = sync.sync_vault(brain.ctx)
    reasons = dict(report.skipped)
    assert "invalid YAML" in reasons["a.md"] and "no frontmatter" in reasons["b.md"]
    assert (brain.repo / ".es/vault/a.md").read_text().startswith("---\nanchors: [unclosed")
    assert card(brain.ctx, APR).text  # nothing else broke


def test_derived_doc_id_and_file_unchanged(brain):
    path = write(
        brain,
        "30-Flows/offer.md",
        "---\nanchors: {node_ids: [shop.api.routes.get_offer]}\n---\nbody\n",
    )
    before = path.read_text()
    sync.sync_vault(brain.ctx)
    row = brain.db.execute("SELECT doc_id FROM docs WHERE path = '30-Flows/offer.md'").fetchone()
    assert row[0] == sync.derived_doc_id("30-Flows/offer.md") and path.read_text() == before


def test_flag_from_the_vault(brain):
    note = (
        "---\nanchors: {node_ids: [shop.utils.clamp]}\n"
        "flags: {level: orange, reason: shared}\n---\n"
    )
    path = write(brain, "f.md", note)
    report = sync.sync_vault(brain.ctx)
    assert report.flags_set == ["shop.utils.clamp"]
    flag = list_flags(brain.ctx)[0]
    assert flag["set_by"] == f"vault:{sync.derived_doc_id('f.md')}" and flag["level"] == "orange"
    import os

    path.write_text("---\nanchors: {node_ids: [shop.utils.clamp]}\n---\n")
    os.utime(path, (path.stat().st_atime + 5, path.stat().st_mtime + 5))
    report = sync.sync_vault(brain.ctx)
    assert report.flags_removed == ["shop.utils.clamp"] and list_flags(brain.ctx) == []


def test_deleted_note_is_removed(brain):
    path = write(brain, "20-Data/pricing.md", NOTE)
    sync.sync_vault(brain.ctx)
    path.unlink()
    report = sync.sync_vault(brain.ctx)
    assert report.removed == ["20-Data/pricing.md"]
    assert "price never drops" not in card(brain.ctx, APR).text
    assert brain.db.execute("SELECT count(*) FROM claims").fetchone()[0] == 0


def test_review_packet_lists_note_invariants(brain):
    write(brain, "20-Data/pricing.md", NOTE)
    s = sessions.touch(brain.ctx, "s1", "claude")
    path = brain.repo / "apps/shop/shop/pricing/rules.py"
    path.write_text(
        path.read_text().replace(
            "price = region_adj(price, region)", "price = region_adj(price, region) * 1"
        )
    )
    gates.post_edit(brain.ctx, gates.EditRequest(s.id, "claude", brain.repo, str(path), None, True))
    packet = review.review_start(brain.ctx, s)  # syncs the vault first
    assert {
        "node_id": APR,
        "text": "price never drops below the segment floor",
        "rule_id": "pricing",
    } in packet["invariants"]


def test_skeleton_notes_synced_at_init_and_mtime_scan(brain):
    assert changed_files(brain.ctx) == []
    write(brain, "20-Data/pricing.md", NOTE)
    assert changed_files(brain.ctx) == ["20-Data/pricing.md"]


def test_note_whose_doc_id_changes_syncs(brain):
    body = (
        "---\nanchors: {node_ids: [shop.utils.clamp]}\n---\n- Clamp is inclusive [verified] ^c-1\n"
    )
    path = write(brain, "20-Data/clamp.md", body)
    sync.sync_vault(brain.ctx)
    path.write_text(body.replace("---\nanchors", "---\ndoc_id: clamp-note\nanchors", 1))
    report = sync.sync_vault(brain.ctx)  # docs.path is unique: no IntegrityError
    assert not report.skipped
    rows = brain.db.execute("SELECT doc_id FROM docs WHERE path = '20-Data/clamp.md'").fetchall()
    assert [r[0] for r in rows] == ["clamp-note"]
    claims = brain.db.execute("SELECT id FROM claims WHERE doc_id = 'clamp-note'").fetchall()
    assert [r[0] for r in claims] == ["clamp-note#c-1"]


def test_note_never_overwrites_or_removes_a_flag_it_did_not_set(brain):
    from esworkflow.guard.flags import set_flag

    set_flag(brain.ctx, "shop.utils.clamp", "red", "public contract", "cli")
    flagged = (
        "---\nanchors: {node_ids: [shop.utils.clamp]}\nflags: {level: watch, reason: minor}\n---\n"
    )
    path = write(brain, "20-Data/clamp-flag.md", flagged)
    report = sync.sync_vault(brain.ctx)
    assert any("set by cli" in w for w in report.warnings)
    flags = {f["node_id"]: f for f in list_flags(brain.ctx)}
    assert flags["shop.utils.clamp"]["level"] == "red"
    path.write_text("---\nanchors: {node_ids: [shop.utils.clamp]}\n---\n")
    sync.sync_vault(brain.ctx)
    flags = {f["node_id"]: f for f in list_flags(brain.ctx)}
    assert flags["shop.utils.clamp"]["level"] == "red"  # still there
