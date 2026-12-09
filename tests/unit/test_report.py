"""`es report` on a fixed database (sprint 4 step 4). Every number is computed by hand in the
comments."""

import json
import re
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from esworkflow import db
from esworkflow.config import Config
from esworkflow.memory import handoff
from esworkflow.report import report as rep

NOW = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)  # ISO week 2026-W50; window W49 + W50
W49, W50 = "2026-W49", "2026-W50"


def make_ctx(tmp_path):
    brain = tmp_path / ".es"
    db.create_brain_folder(brain)
    conn = db.open_brain_db(brain)
    return SimpleNamespace(conn=conn, brain=brain, root=tmp_path, branch="main", config=Config())


def insert(conn, table, **values):
    cols = ", ".join(values)
    marks = ", ".join("?" * len(values))
    conn.execute(f"INSERT INTO {table}({cols}) VALUES ({marks})", tuple(values.values()))


def session(conn, sid, provider, started):
    insert(
        conn,
        "sessions",
        id=sid,
        provider=provider,
        worktree="/w",
        branch="main",
        started_at=started,
        last_seen_at=started,
    )


def change(conn, sid, node, at):
    insert(conn, "session_changes", session_id=sid, node_id=node, change="modified",
           snapshot_id=1, created_at=at)  # fmt: skip


def mistake(conn, mid, sid, provider, kind, by, at, lesson=None):
    insert(conn, "mistakes", id=mid, session_id=sid, provider=provider, kind=kind,
           detected_by=by, what=mid, lesson_id=lesson, created_at=at)  # fmt: skip


def hook(conn, sid, provider, event, decision, nodes, at, ms, tokens=0, cards=0, hits=0,
         error=None, misses=0):  # fmt: skip
    insert(conn, "hook_log", session_id=sid, provider=provider, event=event,
           node_ids=json.dumps(nodes), decision=decision, tokens_added=tokens, cards=cards,
           cache_hits=hits, cache_misses=misses, ms=ms, error=error, created_at=at)  # fmt: skip


@pytest.fixture
def fixed(tmp_path):
    ctx = make_ctx(tmp_path)
    c = ctx.conn
    # sessions: c1, c2 claude in W50; x1 codex in W49; old outside the window
    session(c, "c1", "claude", "2026-12-08T09:00:00Z")
    session(c, "c2", "claude", "2026-12-08T10:00:00Z")
    session(c, "x1", "codex", "2026-12-02T09:00:00Z")
    session(c, "old", "claude", "2026-11-10T09:00:00Z")
    # changes: c1 -> n1 (twice), n2; x1 -> n3; old -> n1
    change(c, "c1", "n1", "2026-12-08T09:05:00Z")
    change(c, "c1", "n1", "2026-12-08T09:20:00Z")
    change(c, "c1", "n2", "2026-12-08T09:10:00Z")
    change(c, "x1", "n3", "2026-12-02T09:05:00Z")
    change(c, "old", "n1", "2026-11-10T09:05:00Z")
    insert(c, "lessons", id="L-01", text="t", kind="missed_caller", last_seen="t", created_at="t")
    mistake(c, "m-0001", "old", "claude", "missed_caller", "user", "2026-11-10T10:00:00Z", "L-01")
    mistake(c, "m-0002", "c1", "claude", "broke_invariant", "self", "2026-12-08T09:30:00Z", "L-01")
    mistake(c, "m-0003", "c1", "claude", "missed_caller", "user", "2026-12-08T09:40:00Z")
    mistake(c, "m-0004", "x1", "codex", "skipped_test", "check", "2026-12-02T10:00:00Z")
    mistake(c, "m-0005", None, "codex", "other", "reviewer", "2026-12-03T10:00:00Z")
    insert(c, "reviews", session_id="c1", changed_nodes="[]", affected_nodes="[]",
           started_at="t", submitted_at="2026-12-08T09:55:00Z")  # fmt: skip
    insert(c, "reviews", session_id="x1", changed_nodes="[]", affected_nodes="[]",
           started_at="t")  # fmt: skip
    # hooks
    hook(c, "c1", "claude", "pre-edit", "ask", ["n1"], "2026-12-08T09:04:00Z", 10)
    hook(c, "c1", "claude", "post-edit", "none", ["n1"], "2026-12-08T09:05:00Z", 20)  # allowed
    hook(c, "c1", "claude", "pre-edit", "ask", ["n2"], "2026-12-08T09:08:00Z", 30)
    hook(c, "c1", "claude", "post-edit", "none", ["n2"], "2026-12-08T09:12:00Z", 40)  # 240 s
    # three cards looked up (two cached), one sent: the hit rate is 2 of 3 lookups, not of cards
    hook(c, "c1", "claude", "pre-edit", "allow", ["n1"], "2026-12-08T09:15:00Z", 50, 400, 1, 2,
         misses=1)  # fmt: skip
    hook(c, "c1", "claude", "pre-edit", "deny", [], "2026-12-08T09:16:00Z", 60)  # path rule
    hook(c, "c1", "claude", "stop", "block", [], "2026-12-08T09:50:00Z", 70, error="boom")
    hook(c, "c2", "claude", "session-start", "none", [], "2026-12-08T10:00:00Z", 5, 100)
    hook(c, "x1", "codex", "pre-edit", "deny", ["n3"], "2026-12-02T09:03:00Z", 15)
    hook(c, "x1", "codex", "pre-edit", "deny", ["n3"], "2026-12-02T09:04:00Z", 25)
    hook(c, "x1", "codex", "pre-edit", "allow", ["n3"], "2026-12-02T09:06:00Z", 35, 300, 1, 1)
    hook(c, None, "claude", "session-start", "none", [], "2026-12-07T08:00:00Z", 1)
    insert(c, "approvals", target="n3", granted_at="t", expires_at="t", used_by_session="x1",
           used_at="2026-12-02T09:05:00Z")  # fmt: skip
    # cards sent: n1 used (changed later), n2 used (named in a tool call later), n9 unused,
    # n3 used (no sent time: any change counts)
    for sid, node, detail, tok, sent in [
        ("c1", "n1", "full", 300, "2026-12-08T09:14:00Z"),
        ("c1", "n2", "brief", 40, "2026-12-08T09:15:00Z"),
        ("c1", "n9", "brief", 30, "2026-12-08T09:15:00Z"),
        ("x1", "n3", "full", 200, None),
    ]:
        insert(c, "session_cards", session_id=sid, node_id=node, card_hash="h", detail=detail,
               tokens=tok, sent_at=sent)  # fmt: skip
    insert(c, "tool_log", session_id="c1", provider="claude", tool="node_card",
           node_ids='["n2"]', ms=1, created_at="2026-12-08T09:30:00Z")  # fmt: skip
    for node, detail, tok in [("a", "full", 100), ("b", "full", 200), ("c", "full", 300),
                              ("a", "brief", 20)]:  # fmt: skip
        insert(c, "card_cache", node_id=node, branch="main", detail=detail, card_key="k",
               text="x", token_count=tok, built_at="t")  # fmt: skip
    for i, (rating, mech) in enumerate([("good", 0), ("bad", 0), (None, 1)]):
        insert(c, "handoffs", session_id=f"h{i}", provider="claude", goal="g", rating=rating,
               mechanical=mech, created_at=f"2026-12-0{i + 1}T00:00:00Z")  # fmt: skip
    for doc, gen, status, nodes in [
        ("d1", "es-skeleton", "stale", ["n1"]),
        ("d2", None, "stale", ["n1"]),
        ("d3", "es-enrich", "current", ["n3"]),
        ("d4", None, "current", []),
    ]:
        insert(c, "docs", doc_id=doc, path=f"{doc}.md", type="symbol", status=status,
               generated_by=gen, node_ids=json.dumps(nodes))  # fmt: skip
    insert(c, "meta", key="init_timings", value=json.dumps(
        {"started_at": "t", "graph": 1.5, "skeleton": 0.5, "chunks": 1.0, "embeddings": 30.0}
    ))  # fmt: skip
    bench_dir = ctx.brain / "vault" / "_bench"
    bench_dir.mkdir(parents=True)
    (bench_dir / "latest.json").write_text(json.dumps({"code": {
        "date": "2026-12-05T00:00:00Z", "queries": 40, "fts": {"recall": {"5": 0.8}},
        "models": [{"key": "m", "error": None, "hybrid": {"recall": {"5": 0.95}}}],
    }}))  # fmt: skip
    return ctx


def r(num, den, value):
    return {"num": num, "den": den, "value": value}


def test_agent_numbers(fixed):
    report = rep.build_report(fixed, weeks=2, now=NOW)
    assert report["weeks"] == [W49, W50]
    assert report["columns"] == [f"{W49} codex", f"{W50} claude", "total"]
    total = report["agent"]["total"]
    assert total == {
        "sessions": 3,
        "sessions_changed_code": 2,
        "changed_nodes": 3,
        "mistakes": 4,
        "mistakes_by_kind": {
            "broke_invariant": 1,
            "missed_caller": 1,
            "other": 1,
            "skipped_test": 1,
        },
        "mistakes_by_detected_by": {"check": 1, "reviewer": 1, "self": 1, "user": 1},
        "escaped_mistake_rate": r(2, 2, 1.0),
        "mistakes_per_100_changed_nodes": r(4, 3, 133.3333),
        "self_catch_rate": r(1, 4, 0.25),
        "repeat_rate": r(1, 4, 0.25),
        "review_coverage": r(1, 2, 0.5),
    }
    claude = report["agent"][f"{W50} claude"]
    assert (claude["sessions"], claude["sessions_changed_code"], claude["changed_nodes"]) == (
        2,
        1,
        2,
    )
    assert claude["mistakes_per_100_changed_nodes"] == r(2, 2, 100.0)
    assert claude["repeat_rate"] == r(1, 2, 0.5)
    codex = report["agent"][f"{W49} codex"]
    assert codex["mistakes"] == 2 and codex["self_catch_rate"] == r(0, 2, 0.0)
    assert codex["review_coverage"] == r(0, 1, 0.0)


def test_guardrail_numbers(fixed):
    report = rep.build_report(fixed, weeks=2, now=NOW)
    g = report["guardrail"]["total"]
    assert g["red_flag_stops"] == 4  # two asks, two denies; the path rule deny is not a flag
    assert g["stop_approval_rate_claude"] == r(1, 2, 0.5)
    assert g["stop_approval_rate_codex"] == r(1, 2, 0.5)
    assert g["hook_latency"] == {
        "post-edit": {"n": 2, "p50_ms": 30.0, "p95_ms": 40.0},
        "pre-edit": {"n": 7, "p50_ms": 30.0, "p95_ms": 60.0},
        "session-start": {"n": 2, "p50_ms": 3.0, "p95_ms": 5.0},
        "stop": {"n": 1, "p50_ms": 70.0, "p95_ms": 70.0},
    }
    assert (g["hook_errors"], g["hook_calls"]) == (1, 12)
    assert (g["context_added_mean"], g["context_added_p95"]) == (266.7, 400)
    assert g["card_use"] == r(3, 4, 0.75)
    assert g["card_cache_hit_rate"] == r(3, 4, 0.75)  # hits of lookups, not of cards sent
    codex = report["guardrail"][f"{W49} codex"]
    assert codex["stop_approval_rate_claude"] == r(0, 0, None)
    assert codex["red_flag_stops"] == 2


def test_retrieval_numbers(fixed):
    ret = rep.build_report(fixed, weeks=2, now=NOW)["retrieval"]
    assert ret["recall_at_5"] == {
        "code": {
            "mode": "hybrid",
            "model": "m",
            "value": 0.95,
            "date": "2026-12-05T00:00:00Z",
            "queries": 40,
        }
    }
    assert ret["handoff_success"] == r(1, 2, 0.5) and ret["handoffs_unrated"] == 1
    assert ret["mechanical_handoff_share"] == r(1, 3, 0.3333)
    assert ret["stale_note_share"] == r(1, 3, 0.3333)
    assert ret["note_coverage"] == r(2, 3, 0.6667)
    assert ret["card_size_full"] == {"n": 3, "median": 200, "p95": 300}
    assert ret["setup_time"]["graph"] == 1.5 and ret["setup_time"]["embeddings"] == 30.0


def test_provider_filter(fixed):
    report = rep.build_report(fixed, weeks=2, provider="claude", now=NOW)
    assert report["columns"] == [f"{W50} claude", "total"]
    assert report["agent"]["total"]["sessions"] == 2
    assert report["guardrail"]["total"]["stop_approval_rate_codex"] == r(0, 0, None)


def test_render_shows_counts_and_na(fixed):
    text = rep.render(rep.build_report(fixed, weeks=2, now=NOW))
    assert "## Agent quality" in text and "## Guardrail quality" in text
    assert "## Retrieval and memory" in text
    assert "25% (1/4)" in text  # self-catch rate with its counts
    assert "133.3 (4/3)" in text
    assert "n/a (0/0)" in text  # claude stop approvals in the codex column
    assert "0.95 (hybrid m, 40 queries" in text


def test_baseline_adds_a_change_column(fixed):
    first = rep.build_report(fixed, weeks=2, now=NOW)
    rep.set_baseline(fixed, first)
    mistake(fixed.conn, "m-0006", "c1", "claude", "other", "self", "2026-12-08T09:45:00Z")
    second = rep.build_report(fixed, weeks=2, now=NOW)
    assert second["change"]["agent.mistakes"] == 1
    assert second["change"]["agent.self_catch_rate"] == pytest.approx(0.4 - 0.25)
    text = rep.render(second)
    assert "| change" in text and "+1" in text
    assert rep.build_report(fixed, weeks=2, provider="codex", now=NOW).get("change") is None


def test_empty_database(tmp_path):
    ctx = make_ctx(tmp_path)
    report = rep.build_report(ctx, weeks=4, now=NOW)
    assert report["columns"] == ["total"]
    assert report["agent"]["total"]["escaped_mistake_rate"] == r(0, 0, None)
    assert report["guardrail"]["total"]["context_added_mean"] is None
    text = rep.render(report)
    assert "n/a (0/0)" in text and "no benchmark" in text
    assert re.search(r"\| setup time \(last es init\) +\| n/a +\|", text)


def test_handoff_rating(fixed):
    conn = fixed.conn
    conn.execute("UPDATE handoffs SET consumed_by = 's9' WHERE session_id = 'h0'")
    rated = handoff.rate(fixed, "bad")
    assert rated.session_id == "h0"  # the newest consumed handoff, not the newest one
    newest = handoff.rate(fixed, "good", handoff_id=3)
    assert newest.id == 3
    ratings = [row[0] for row in conn.execute("SELECT rating FROM handoffs ORDER BY id")]
    assert ratings == ["bad", "bad", "good"]
