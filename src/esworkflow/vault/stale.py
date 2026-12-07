"""Stale notes: a note is stale when a node in its `anchors.node_hashes` changed or is gone.

Skeleton notes are never stale (they are regenerated). Standard library only: the post-edit
hook runs this for the notes anchored to the nodes it just re-indexed.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from esworkflow import db

SKELETON = "es-skeleton"


@dataclass
class StaleReport:
    checked: int = 0
    became_stale: list[str] = field(default_factory=list)  # note paths
    became_current: list[str] = field(default_factory=list)


@dataclass
class StaleNote:
    path: str
    doc_id: str
    changed: list[str]  # node ids whose hash differs
    missing: list[str]  # node ids that no longer exist


def _current_hashes(ctx, node_ids: list[str]) -> dict[str, str]:
    if not node_ids:
        return {}
    marks = ",".join("?" * len(node_ids))
    rows = ctx.conn.execute(
        f"SELECT node_id, content_hash FROM node_versions WHERE branch = ? "
        f"AND valid_to IS NULL AND node_id IN ({marks})",
        (ctx.branch, *node_ids),
    ).fetchall()
    return {r["node_id"]: r["content_hash"] for r in rows}


def compare(ctx, hashes: dict[str, str]) -> tuple[list[str], list[str]]:
    current = _current_hashes(ctx, list(hashes))
    changed = [n for n, h in hashes.items() if n in current and current[n] != h]
    missing = [n for n in hashes if n not in current]
    return changed, missing


def _candidates(ctx, node_ids: list[str] | None):
    sql = (
        "SELECT doc_id, path, node_hashes, status FROM docs "
        "WHERE coalesce(generated_by, '') != ? AND node_hashes NOT IN ('', '{}')"
    )
    rows = ctx.conn.execute(sql, (SKELETON,)).fetchall()
    if node_ids is None:
        return rows
    wanted = set(node_ids)
    return [r for r in rows if wanted & set(json.loads(r["node_hashes"] or "{}"))]


def detect_stale(ctx, node_ids: list[str] | None = None) -> StaleReport:
    """Set `docs.status` to stale or current. With `node_ids`, only notes anchored to them."""
    report = StaleReport()
    touched_nodes: set[str] = set()
    for row in _candidates(ctx, node_ids):
        report.checked += 1
        hashes = json.loads(row["node_hashes"] or "{}")
        changed, missing = compare(ctx, hashes)
        status = "stale" if changed or missing else "current"
        if status == row["status"]:
            continue
        with db.transaction(ctx.conn):
            ctx.conn.execute("UPDATE docs SET status = ? WHERE doc_id = ?", (status, row["doc_id"]))
        (report.became_stale if status == "stale" else report.became_current).append(row["path"])
        touched_nodes |= set(hashes)
    if touched_nodes:
        from esworkflow.cards import cache

        cache.invalidate(ctx, cache.with_descendants(ctx, sorted(touched_nodes)))
    return report


def stale_notes(ctx) -> list[StaleNote]:
    out = []
    for row in ctx.conn.execute(
        "SELECT doc_id, path, node_hashes FROM docs WHERE status = 'stale' ORDER BY path"
    ):
        changed, missing = compare(ctx, json.loads(row["node_hashes"] or "{}"))
        out.append(StaleNote(row["path"], row["doc_id"], changed, missing))
    return out


def possibly_outdated(ctx) -> list[tuple[str, str, float]]:
    """Second, optional signal (`stale.similarity_threshold` > 0, vectors available): claims of
    stale notes whose vector is far from the vector of their node's current code. Returns
    (claim id, claim text, cosine). It never sets a status."""
    threshold = ctx.config.stale_similarity_threshold
    if threshold <= 0:
        return []
    try:
        from esworkflow.embed import models, store
        from esworkflow.embed.client import cosine_from_distance  # noqa: F401

        model = models.ready(ctx, "code")  # claims are compared with code
        if model is None:
            return []
        store.enable(ctx.conn)
    except Exception:  # noqa: BLE001 - the vector signal is optional
        return []
    out = []
    for row in ctx.conn.execute(
        "SELECT c.id, c.text, c.node_ids FROM claims c JOIN docs d ON d.doc_id = c.doc_id "
        "WHERE d.status = 'stale'"
    ):
        claim_vec = _chunk_vector(ctx, model, "claim", row["id"], "")
        for node_id in json.loads(row["node_ids"] or "[]"):
            code_vec = _chunk_vector(ctx, model, "code", node_id, ctx.branch)
            if claim_vec is None or code_vec is None:
                continue
            cosine = sum(a * b for a, b in zip(claim_vec, code_vec, strict=False))
            if cosine < threshold:
                out.append((row["id"], row["text"], round(cosine, 3)))
    return out


def _chunk_vector(ctx, model, kind: str, ref_id: str, branch: str):
    from esworkflow.embed import store

    row = ctx.conn.execute(
        "SELECT id FROM chunks WHERE kind = ? AND ref_id = ? AND part = 0 AND branch = ?",
        (kind, ref_id, branch),
    ).fetchone()
    return store.get_vector(ctx.conn, model.table, row[0]) if row else None


def verify_note(ctx, rel_path: str) -> dict[str, str]:
    """`es mem verify`: write the current hashes of the note's anchors into
    `anchors.node_hashes` and today's date into `knowledge.last_verified`. The one case where es
    edits a note written by a person, and only on this explicit command."""
    import yaml

    from esworkflow.timeutil import utc_now
    from esworkflow.vault import frontmatter
    from esworkflow.vault.files import vault_dir, write_atomic
    from esworkflow.vault.sync import sync_vault

    path = vault_dir(ctx) / rel_path
    text = path.read_text(encoding="utf-8")
    fm, body = frontmatter.parse_strict(text)
    anchors = fm.get("anchors") if isinstance(fm.get("anchors"), dict) else {}
    node_ids = [str(n) for n in anchors.get("node_ids") or []]
    hashes = _current_hashes(ctx, node_ids)
    anchors["node_hashes"] = {n: hashes[n] for n in node_ids if n in hashes}
    fm["anchors"] = anchors
    knowledge = fm.get("knowledge") if isinstance(fm.get("knowledge"), dict) else {}
    knowledge["last_verified"] = utc_now()[:10]
    fm["knowledge"] = knowledge
    head = yaml.safe_dump(
        fm, sort_keys=False, default_flow_style=None, allow_unicode=True, width=100
    )
    write_atomic(path, f"---\n{head}---\n{body}")
    sync_vault(ctx, force=True, only=[rel_path])
    detect_stale(ctx)
    return anchors["node_hashes"]
