import asyncio
import json
import os
import sys
from pathlib import Path

import pytest

from esworkflow import jsoncap
from esworkflow.guard.flags import set_flag
from esworkflow.mcp import tools

ES_MCP = Path(sys.executable).parent / "es-mcp"
APR = "shop.pricing.rules.apply_pricing_rules"
NAMES = {
    "locate",
    "node_card",
    "impact",
    "history",
    "mistake_get",
    "handoff_read",
    "handoff_write",
    "note_add",
    "mistake_log",
    "review_start",
    "review_submit",
}


@pytest.fixture
def mcp_env(brain, monkeypatch):
    monkeypatch.chdir(brain.repo)
    monkeypatch.setenv("ES_PROVIDER", "claude")
    monkeypatch.delenv("ES_SESSION_ID", raising=False)
    return brain


def test_locate_and_card(mcp_env):
    found = tools.call("locate", query="offer price floor", k=3)
    assert found["results"][0]["node_id"] in (APR, "shop.pricing.rules._segment_floor")
    assert set(found["results"][0]) == {
        "node_id",
        "kind",
        "path",
        "line",
        "summary",
        "score",
        "source",
        "language",  # sprint 5: fields are only added
    }
    card = tools.call("node_card", target=APR)
    assert card["cards"][0]["text"].startswith(f"[node] {APR} (function")
    assert card["cards"][0]["tokens"] > 0


def test_node_card_for_a_file(mcp_env):
    set_flag(mcp_env.ctx, "shop.pricing.rules.region_adj", "red", "money", "cli")
    result = tools.call("node_card", target="apps/shop/shop/pricing/rules.py")
    details = {c["node_id"]: c["detail"] for c in result["cards"]}
    assert list(details.values()).count("full") == 5 and "brief" in details.values()
    assert details["shop.pricing.rules.region_adj"] == "full"
    rows = mcp_env.db.execute("SELECT count(*) FROM session_cards").fetchone()[0]
    assert rows == len(result["cards"])


def test_impact_history_and_mistakes(mcp_env):
    result = tools.call("impact", target="shop.utils.clamp", hops=1)
    assert result["changed"] == ["shop.utils.clamp"]
    assert {a["node_id"] for a in result["affected"]} == {APR}
    versions = tools.call("history", target=APR)["versions"]
    assert versions[0]["change"] == "added" and versions[0]["by"] == "Test User"
    logged = tools.call("mistake_log", kind="missed_caller", what="forgot a caller", node_ids=[APR])
    assert logged == {"id": "m-0001", "lesson_id": "L-01", "lesson_count": 1}
    got = tools.call("mistake_get", ids=["m-0001"])["mistakes"][0]
    assert got["detected_by"] == "self" and got["lesson"] == "forgot a caller"
    assert "error" in tools.call("mistake_get", ids=[f"m-{i:04d}" for i in range(11)])


def test_notes_handoff_and_review(mcp_env, monkeypatch):
    assert tools.call("note_add", text="floors are per segment", kind="stated", node_ids=[APR]) == {
        "id": "n-0001"
    }
    assert "verified" in tools.call("note_add", text="x", kind="verified")["error"]
    written = tools.call("handoff_write", goal="lower floors", done=["a"], next=["b"])
    assert written["words"] == 4 and written["id"] == 1
    monkeypatch.setenv("ES_PROVIDER", "codex")
    read = tools.call("handoff_read")["handoff"]
    assert read["goal"] == "lower floors" and read["provider"] == "claude"
    packet = tools.call("review_start")
    assert packet["changed_nodes"] == []
    result = tools.call("review_submit", items=[], tests_run=[], skipped=["nothing"], mistakes=[])
    assert result["open_questions"] == ["nothing"]


def test_errors_are_objects(mcp_env):
    assert "unknown node or file" in tools.call("node_card", target="shop.nope")["error"]
    assert "error" in tools.call("node_card", target=APR, detail="huge")
    rows = mcp_env.db.execute("SELECT tool, error FROM tool_log").fetchall()
    assert [r["tool"] for r in rows] == ["node_card", "node_card"]
    assert all(r["error"] for r in rows)


def test_response_cap(mcp_env, monkeypatch):
    monkeypatch.setitem(
        tools.TOOLS, "locate", lambda ctx, s, **kw: {"results": [{"x": "y" * 500}] * 100}
    )
    result = tools.call("locate", query="x")
    assert result["truncated"] is True and jsoncap.size(result) <= 8000


def test_no_brain(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for name in NAMES:
        assert tools.call(name) == {"error": "no brain in this repository, run es init"}


def test_no_tool_changes_flags_rules_or_lessons():
    for name in NAMES:
        for word in ("flag", "rule", "lesson", "verif", "approve"):
            assert word not in name


async def _protocol(cwd: Path) -> tuple[set[str], dict]:
    from mcp import Client, StdioServerParameters

    env = {
        "PATH": os.environ.get("PATH", ""),
        "ES_PROVIDER": "claude",
        "HOME": os.environ.get("HOME", ""),
    }
    server = StdioServerParameters(command=str(ES_MCP), args=[], env=env, cwd=cwd)
    async with Client(server) as client:
        listed = await client.list_tools()
        result = await client.call_tool("locate", {"query": "clamp", "k": 2})
        data = result.structured_content
        if data is None:
            data = json.loads(result.content[0].text)
        return {t.name for t in listed.tools}, data


def test_protocol_over_stdio(brain):
    names, data = asyncio.run(_protocol(brain.repo))
    assert names == NAMES
    assert data["results"][0]["node_id"] == "shop.utils.clamp"


def test_protocol_without_brain(tmp_path):
    names, data = asyncio.run(_protocol(tmp_path))
    assert names == NAMES
    assert data == {"error": "no brain in this repository, run es init"}
