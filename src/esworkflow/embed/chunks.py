"""Chunks for every kind: code, note, claim, episode, mistake.

One text builder per kind, used both by `rebuild_chunks` and by the memory writers, so a chunk's
text (and so its hash, its keyword entry and its vector) is the same whichever path wrote it.
A chunk row is replaced only when its hash changes. Standard library only.

`CHUNK_FORMAT` names the shape of the texts these builders produce. `rebuild_chunks` records it
per branch in `meta` (`chunk_format:<branch>`); `ensure_current` rebuilds the chunks of a brain
written by older builders, so nothing embeds text that the next `es index` would replace. Bump it
whenever a builder's output changes.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field

from esworkflow import db
from esworkflow.tokens import tokens

CHUNK_FORMAT = "3"  # 1: sprint 1 keyword chunks; 2: sprint 3 builders; 3: code starts with
# the language name (sprint 5)
SPLIT_ABOVE = 800
PART_SIZE = 600
OVERLAP = 80
SHARED_BRANCH = ""  # notes, claims, episodes and mistakes belong to no branch
KINDS = ("code", "note", "claim", "episode", "mistake")


@dataclass
class ChunkReport:
    inserted: int = 0
    updated: int = 0
    unchanged: int = 0
    deleted: int = 0
    by_kind: dict[str, int] = field(default_factory=dict)


def content_hash(text: str) -> str:
    return "sha1:" + hashlib.sha1(text.encode("utf-8")).hexdigest()


# ---- text builders --------------------------------------------------------------------------


def code_text(node_id: str, doc: str | None, source: str, language: str = "python") -> str:
    """`python # shop.pricing.rules.apply_pricing_rules`, the doc line, then the source."""
    head = f"{language or 'python'} # {node_id}\n" + (f"{doc}\n" if doc else "")
    return head + source


def mistake_text(kind: str, what: str, fix: str = "", lesson: str | None = None) -> str:
    text = f"{kind}: {what}"
    if fix:
        text += f" Fix: {fix}"
    if lesson:
        text += f" Lesson: {lesson}"
    return text


def claim_text(text: str, node_ids: list[str]) -> str:
    return f"{', '.join(node_ids)}: {text}" if node_ids else text


def episode_text(summary: str) -> str:
    return summary


def split_text(text: str, overlap: int = OVERLAP) -> list[str]:
    """Text above SPLIT_ABOVE tokens in parts of about PART_SIZE tokens, on line boundaries,
    each part repeating about `overlap` tokens of the end of the previous one."""
    if tokens(text) <= SPLIT_ABOVE:
        return [text]
    lines = text.splitlines(keepends=True)
    parts: list[str] = []
    current: list[str] = []
    size = 0
    for line in lines:
        n = tokens(line)
        if current and size + n > PART_SIZE:
            parts.append("".join(current))
            carry: list[str] = []
            carried = 0
            for prev in reversed(current):
                if carried + tokens(prev) > overlap:
                    break
                carry.insert(0, prev)
                carried += tokens(prev)
            current, size = carry, carried
        current.append(line)
        size += n
    if current:
        parts.append("".join(current))
    return parts


# ---- rebuild ------------------------------------------------------------------------------


def _wanted(ctx) -> dict[tuple[str, str, int, str], dict]:
    from esworkflow.vault import frontmatter  # yaml: never on the hook path
    from esworkflow.vault.files import vault_dir

    conn = ctx.conn
    wanted: dict[tuple[str, str, int, str], dict] = {}

    def add(kind, ref_id, branch, node_id, path, text, split=False):
        for part, piece in enumerate(split_text(text) if split else [text]):
            wanted[(kind, ref_id, part, branch)] = {
                "node_id": node_id,
                "path": path,
                "text": piece,
            }

    for r in conn.execute(
        "SELECT nv.node_id, nv.path, nv.text, nv.doc, n.language FROM node_versions nv "
        "JOIN nodes n "
        "ON n.id = nv.node_id WHERE nv.branch = ? AND nv.valid_to IS NULL AND n.external = 0",
        (ctx.branch,),
    ):
        add(
            "code",
            r["node_id"],
            ctx.branch,
            r["node_id"],
            r["path"],
            code_text(r["node_id"], r["doc"], r["text"], r["language"]),
            split=True,
        )

    vault = vault_dir(ctx)
    for r in conn.execute("SELECT doc_id, path, node_ids FROM docs"):
        file = vault / r["path"]
        if not file.is_file():
            continue
        body = frontmatter.body_of(file.read_text(encoding="utf-8", errors="replace"))
        node_ids = json.loads(r["node_ids"] or "[]")
        add(
            "note",
            r["doc_id"],
            SHARED_BRANCH,
            node_ids[0] if len(node_ids) == 1 else None,
            r["path"],
            body,
            split=True,
        )

    for r in conn.execute("SELECT id, text FROM notes WHERE status = 'active'"):
        nodes = [
            n[0]
            for n in conn.execute(
                "SELECT node_id FROM note_nodes WHERE note_id = ? ORDER BY node_id", (r["id"],)
            )
        ]
        add("note", r["id"], SHARED_BRANCH, nodes[0] if len(nodes) == 1 else None, None, r["text"])

    for r in conn.execute(
        "SELECT c.id, c.text, c.node_ids, d.path FROM claims c "
        "LEFT JOIN docs d ON d.doc_id = c.doc_id"
    ):
        nodes = json.loads(r["node_ids"] or "[]")
        add(
            "claim",
            r["id"],
            SHARED_BRANCH,
            nodes[0] if len(nodes) == 1 else None,
            r["path"],
            claim_text(r["text"], nodes),
        )

    for r in conn.execute("SELECT session_id, summary FROM episodes WHERE summary IS NOT NULL"):
        add("episode", r["session_id"], SHARED_BRANCH, None, None, episode_text(r["summary"]))

    for r in conn.execute(
        "SELECT m.id, m.kind, m.what, m.fix, l.text AS lesson FROM mistakes m "
        "LEFT JOIN lessons l ON l.id = m.lesson_id"
    ):
        nodes = [
            n[0]
            for n in conn.execute(
                "SELECT node_id FROM mistake_nodes WHERE mistake_id = ? ORDER BY node_id",
                (r["id"],),
            )
        ]
        add(
            "mistake",
            r["id"],
            SHARED_BRANCH,
            nodes[0] if len(nodes) == 1 else None,
            None,
            mistake_text(r["kind"], r["what"], r["fix"], r["lesson"]),
        )
    return wanted


_SOURCES = {
    "mistake": "SELECT 1 FROM mistakes WHERE id = ?",
    "claim": "SELECT 1 FROM claims WHERE id = ?",
    "episode": "SELECT 1 FROM episodes WHERE session_id = ? AND summary IS NOT NULL",
}


def _written_meanwhile(conn, key: tuple, branch: str) -> bool:
    """The wanted chunks are read before the write transaction. A memory record or a node
    written by another process in between is not in that list, but its source row exists now:
    its chunk must not be deleted as stale. Only part 0 is protected: a later part of a split
    text can be stale while its source exists (the text got shorter)."""
    kind, ref_id, part = key[0], key[1], key[2]
    if part != 0:
        return False
    if kind == "note":
        sql = (
            "SELECT 1 FROM notes WHERE id = ? AND status = 'active' "
            "UNION ALL SELECT 1 FROM docs WHERE doc_id = ?"
        )
        return conn.execute(sql, (ref_id, ref_id)).fetchone() is not None
    if kind == "code":
        return (
            conn.execute(
                "SELECT 1 FROM node_versions WHERE branch = ? AND node_id = ? AND valid_to IS NULL",
                (branch, ref_id),
            ).fetchone()
            is not None
        )
    sql = _SOURCES.get(kind)
    return sql is not None and conn.execute(sql, (ref_id,)).fetchone() is not None


def rebuild_chunks(ctx) -> ChunkReport:
    conn = ctx.conn
    report = ChunkReport()
    wanted = _wanted(ctx)
    with db.transaction(conn):
        existing = {
            (r["kind"], r["ref_id"], r["part"], r["branch"]): (r["id"], r["content_hash"])
            for r in conn.execute(
                "SELECT id, kind, ref_id, part, branch, content_hash FROM chunks "
                "WHERE branch = ? OR branch = ?",
                (ctx.branch, SHARED_BRANCH),
            )
        }
        for key, item in wanted.items():
            digest = content_hash(item["text"])
            old = existing.pop(key, None)
            report.by_kind[key[0]] = report.by_kind.get(key[0], 0) + 1
            if old is None:
                conn.execute(
                    "INSERT INTO chunks(kind, ref_id, part, node_id, path, branch, content_hash, "
                    "text, token_count) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        *key[:3],
                        item["node_id"],
                        item["path"],
                        key[3],
                        digest,
                        item["text"],
                        tokens(item["text"]),
                    ),
                )
                report.inserted += 1
            elif old[1] != digest:
                conn.execute(
                    "UPDATE chunks SET node_id = ?, path = ?, content_hash = ?, text = ?, "
                    "token_count = ? WHERE id = ?",
                    (
                        item["node_id"],
                        item["path"],
                        digest,
                        item["text"],
                        tokens(item["text"]),
                        old[0],
                    ),
                )
                report.updated += 1
            else:
                report.unchanged += 1
        for key, (chunk_id, _) in existing.items():
            if _written_meanwhile(conn, key, ctx.branch):
                continue
            conn.execute("DELETE FROM chunks WHERE id = ?", (chunk_id,))
            report.deleted += 1
        conn.execute(
            "INSERT INTO meta(key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (_format_key(ctx), CHUNK_FORMAT),
        )
    return report


def _format_key(ctx) -> str:
    return f"chunk_format:{ctx.branch}"


def ensure_current(ctx) -> ChunkReport | None:
    """Rebuild the chunks when they were written by older builders (or never recorded their
    format). Returns the rebuild report, or None when they are current."""
    row = ctx.conn.execute("SELECT value FROM meta WHERE key = ?", (_format_key(ctx),)).fetchone()
    if row is not None and row[0] == CHUNK_FORMAT:
        return None
    return rebuild_chunks(ctx)
