import pytest

from esworkflow import sessions
from esworkflow.guard import rules
from esworkflow.memory import MemoryInputError, lessons, mistakes, notes

APR = "shop.pricing.rules.apply_pricing_rules"


@pytest.fixture
def sess(brain):
    return sessions.touch(brain.ctx, "s1", "claude")


def test_add_note_and_recent(brain, sess):
    first = notes.add_note(brain.ctx, "floors are per segment", "stated", [APR], session=sess)
    second = notes.add_note(brain.ctx, "rounding happens last", "inferred", [APR], session=sess)
    assert (first, second) == ("n-0001", "n-0002")
    recent = notes.recent_for_node(brain.ctx, APR)
    assert [n.id for n in recent] == ["n-0002", "n-0001"]
    assert recent[0].provider == "claude" and recent[0].node_ids == [APR]
    hits = brain.db.execute("SELECT * FROM chunks WHERE kind='note' AND ref_id='n-0001'")
    assert hits.fetchone()["text"] == "floors are per segment"


def test_recent_notes_fill_from_ancestors(brain, sess):
    notes.add_note(
        brain.ctx,
        "model contract is stable",
        "stated",
        ["shop.pricing.model.PriceModel"],
        session=sess,
    )
    notes.add_note(
        brain.ctx, "module imports rules lazily", "inferred", ["shop.pricing.model"], session=sess
    )
    recent = notes.recent_for_node(brain.ctx, "shop.pricing.model.PriceModel.predict")
    assert [n.text for n in recent] == ["model contract is stable", "module imports rules lazily"]
    assert recent[0].via == "shop.pricing.model.PriceModel"


@pytest.mark.parametrize(
    "text, kind, nodes, message",
    [
        ("x" * 301, "stated", [], "at most 300"),
        ("two\nlines", "stated", [], "line breaks"),
        ("fact", "verified", [], "verified is not allowed"),
        ("fact", "stated", ["shop.nope"], "unknown node ids: shop.nope"),
        ("api_key = abcdefghijkl", "stated", [], "looks like a secret"),
    ],
)
def test_note_rejections(brain, sess, text, kind, nodes, message):
    with pytest.raises(MemoryInputError) as err:
        notes.add_note(brain.ctx, text, kind, nodes, session=sess)
    assert message in str(err.value)


def test_three_mistakes_make_a_proposed_lesson(brain, sess):
    results = [
        mistakes.log_mistake(
            brain.ctx,
            "missed_caller",
            f"get_offer not updated {i}. More.",
            "",
            [APR],
            detected_by="self",
            session=sess,
        )
        for i in range(3)
    ]
    assert [r.id for r in results] == ["m-0001", "m-0002", "m-0003"]
    assert {r.lesson_id for r in results} == {"L-01"}
    assert [r.lesson_count for r in results] == [1, 2, 3]
    lesson = lessons.get(brain.ctx, "L-01")
    assert lesson.status == "proposed" and lesson.count == 3
    assert lesson.text == "get_offer not updated 0."
    assert lesson.proposal == {
        "check_kind": "review",
        "text": "get_offer not updated 0.",
        "nodes": [APR],
        "severity": "warn",
    }
    rule_id = lessons.accept(brain.ctx, "L-01")
    rule = [r for r in rules.list_rules(brain.ctx) if r["id"] == rule_id][0]
    assert rule["check_kind"] == "review" and rule["severity"] == "warn"
    assert lessons.get(brain.ctx, "L-01").status == "accepted"
    assert lessons.get(brain.ctx, "L-01").promoted_to == rule_id


def test_lesson_matching_by_file_and_kind(brain, sess):
    a = mistakes.log_mistake(
        brain.ctx, "missed_caller", "a", "", [APR], detected_by="self", session=sess
    )
    same_file = mistakes.log_mistake(
        brain.ctx,
        "missed_caller",
        "b",
        "",
        ["shop.pricing.rules.region_adj"],
        detected_by="self",
        session=sess,
    )
    other_kind = mistakes.log_mistake(
        brain.ctx, "skipped_test", "c", "", [APR], detected_by="self", session=sess
    )
    other_file = mistakes.log_mistake(
        brain.ctx, "missed_caller", "d", "", ["shop.utils.clamp"], detected_by="self", session=sess
    )
    assert a.lesson_id == same_file.lesson_id == "L-01"
    assert other_kind.lesson_id == "L-02" and other_file.lesson_id == "L-03"


def test_rejected_lesson_counts_but_is_not_proposed(brain, sess):
    mistakes.log_mistake(brain.ctx, "other", "x", "", [APR], detected_by="self", session=sess)
    lessons.reject(brain.ctx, "L-01")
    for _ in range(3):
        mistakes.log_mistake(brain.ctx, "other", "y", "", [APR], detected_by="self", session=sess)
    lesson = lessons.get(brain.ctx, "L-01")
    assert lesson.count == 4 and lesson.status == "rejected"
    with pytest.raises(MemoryInputError):
        lessons.accept(brain.ctx, "L-01")


def test_mistake_rejections(brain, sess):
    with pytest.raises(MemoryInputError, match="unknown node ids"):
        mistakes.log_mistake(
            brain.ctx, "other", "x", "", ["shop.nope"], detected_by="self", session=sess
        )
    with pytest.raises(MemoryInputError, match="secret"):
        mistakes.log_mistake(
            brain.ctx,
            "other",
            "leaked AKIAABCDEFGHIJKLMNOP",
            "",
            [],
            detected_by="self",
            session=sess,
        )
    with pytest.raises(MemoryInputError, match="kind"):
        mistakes.log_mistake(brain.ctx, "oops", "x", "", [], detected_by="self", session=sess)


def test_mistakes_for_node_and_neighbours(brain, sess):
    mistakes.log_mistake(
        brain.ctx, "other", "on clamp", "", ["shop.utils.clamp"], detected_by="user", session=None
    )
    mistakes.log_mistake(
        brain.ctx, "other", "on rules", "", [APR], detected_by="self", session=sess
    )
    found = mistakes.for_node(brain.ctx, APR)
    assert [(m.what, m.relation) for m in found] == [("on rules", "node"), ("on clamp", "neighbor")]
    full = mistakes.get(brain.ctx, ["m-0002"])[0]
    assert full.node_ids == [APR] and full.lesson_text == "on rules"


def test_past_mistakes_file(brain, sess):
    mistakes.log_mistake(
        brain.ctx,
        "missed_caller",
        "get_offer was not updated.",
        "updated the call",
        [APR],
        detected_by="reviewer",
        session=sess,
    )
    text = (brain.repo / ".es/vault/95-Memory/past-mistakes.md").read_text()
    assert "| L-01 | missed_caller | 1 | open | get_offer was not updated. |" in text
    assert (
        "### m-0001" in text
        and "claude, missed_caller, severity medium, detected by reviewer" in (text)
    )
    assert "Fix: updated the call" in text and "Lesson: L-01" in text


def test_memory_chunks_survive_rebuild(brain, sess):
    from esworkflow.search.fts import rebuild_chunks, search

    notes.add_note(brain.ctx, "the zanzibar discount is legacy", "stated", [], session=sess)
    rebuild_chunks(brain.ctx)
    assert [h.ref_id for h in search(brain.ctx, "zanzibar")] == ["n-0001"]
