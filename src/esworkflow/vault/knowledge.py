"""What synced vault notes say about a node: invariants, test gaps, dependencies, decisions and
open questions. Read by the node card and the review packet. Standard library only."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import PurePosixPath

from esworkflow.graph import query


@dataclass(frozen=True)
class Fact:
    text: str
    label: str  # shown in parentheses: rule id, note name, check id
    stale: bool = False
    node_id: str | None = None

    def render(self) -> str:
        text = " ".join(self.text.split())
        if len(text) > 160:
            text = text[:159] + "…"
        out = f"{text} ({self.label})" if self.label else text
        return out + (" (stale)" if self.stale else "")


def _fm(row) -> dict:
    try:
        data = json.loads(row["frontmatter"] or "{}")
    except (json.JSONDecodeError, TypeError):
        return {}
    return data if isinstance(data, dict) else {}


def anchored(ctx, node_id: str) -> list:
    return ctx.conn.execute(
        "SELECT d.doc_id, d.path, d.type, d.summary, d.status, d.frontmatter, d.generated_by "
        "FROM docs d, json_each(d.node_ids) j WHERE j.value = ? ORDER BY d.path",
        (node_id,),
    ).fetchall()


def _name(row) -> str:
    return PurePosixPath(row["path"]).stem


def _as_list(value) -> list:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def invariants_for(ctx, node_id: str) -> list[Fact]:
    """Review rules and note invariants (`contract.invariants`, `checks`) of the node and its
    `contains` ancestors."""
    targets = [node_id, *query.ancestors(ctx, node_id)]
    out: list[Fact] = []
    for r in ctx.conn.execute(
        "SELECT id, text, spec FROM rules WHERE check_kind = 'review' AND active = 1 ORDER BY id"
    ):
        try:
            nodes = set(json.loads(r["spec"] or "{}").get("nodes") or [])
        except (json.JSONDecodeError, AttributeError):
            nodes = set()
        if nodes & set(targets):
            out.append(Fact(r["text"], f"{r['id']}, review", node_id=node_id))
    out += _test_rule_facts(ctx, node_id, targets)
    seen: set[str] = set()
    for target in targets:
        for row in anchored(ctx, target):
            if row["doc_id"] in seen:
                continue
            seen.add(row["doc_id"])
            fm, stale = _fm(row), row["status"] == "stale"
            contract = fm.get("contract") if isinstance(fm.get("contract"), dict) else {}
            for text in _as_list(contract.get("invariants")):
                if str(text).strip():
                    out.append(Fact(str(text), _name(row), stale, node_id))
            for check in _as_list(fm.get("checks")):
                if isinstance(check, dict) and str(check.get("rule") or "").strip():
                    label = ", ".join(str(x) for x in (check.get("id"), check.get("kind")) if x)
                    out.append(Fact(str(check["rule"]), label or _name(row), stale, node_id))
    return out


def _test_rule_facts(ctx, node_id: str, targets: list[str]) -> list[Fact]:
    """Test rules bound to this node (by `nodes` or `paths`). A rule with neither applies to
    every change; it is not repeated on every card."""
    from esworkflow.guard.rules import active_test_rules, rule_applies

    rules = [r for r in active_test_rules(ctx) if r["spec"].get("paths") or r["spec"].get("nodes")]
    if not rules:
        return []
    info = query.node(ctx, node_id)
    files = [info["path"]] if info and info.get("path") else []
    ancestors = targets[1:]
    return [
        Fact(r["text"], f"{r['id']}, test, {r['severity']}", node_id=node_id)
        for r in rules
        if rule_applies(r, files, [node_id], lambda n: ancestors if n == node_id else [])
    ]


def gaps_for(ctx, node_id: str) -> list[Fact]:
    out = []
    for row in anchored(ctx, node_id):
        fm = _fm(row)
        quality = fm.get("quality") if isinstance(fm.get("quality"), dict) else {}
        for gap in _as_list(quality.get("gaps")):
            if str(gap).strip():
                out.append(Fact(str(gap), "", row["status"] == "stale"))
    return out


def depends_for(ctx, node_id: str) -> list[Fact]:
    out = []
    for row in anchored(ctx, node_id):
        fm, stale = _fm(row), row["status"] == "stale"
        for rel in _as_list(fm.get("relations")):
            if isinstance(rel, dict) and rel.get("type") and rel.get("target"):
                out.append(Fact(f"{rel['type']} {rel['target']}", "", stale))
        facets = fm.get("facets") if isinstance(fm.get("facets"), dict) else {}
        for name in _as_list(facets.get("config")):
            if str(name).strip():
                out.append(Fact(f"configured_by {name}", "", stale))
    return out


def decisions_for(ctx, node_id: str) -> list[Fact]:
    return [
        Fact(f"{_name(row)}: {row['summary'] or ''}".rstrip(": "), "", row["status"] == "stale")
        for row in anchored(ctx, node_id)
        if row["type"] == "decision"
    ]


def open_for(ctx, node_id: str) -> list[Fact]:
    rows = ctx.conn.execute(
        "SELECT c.text, d.status FROM claims c JOIN docs d ON d.doc_id = c.doc_id, "
        "json_each(c.node_ids) j WHERE j.value = ? AND c.label = 'question' ORDER BY c.id",
        (node_id,),
    ).fetchall()
    return [Fact(r["text"], "", r["status"] == "stale") for r in rows]
