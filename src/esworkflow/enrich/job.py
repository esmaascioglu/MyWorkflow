"""Enrichment: ask a language model to describe important nodes, as `[inferred]` claims.

It sends source code to the developer's agent provider and costs tokens, so it is off until the
developer sets `[enrich] enabled = true` or runs `es enrich run`. The model runs as a plain
subprocess (never through a shell) in an empty temporary folder. A person's note is never
overwritten, the job never sets a flag, and it never writes `[verified]`.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from esworkflow import db, gitutil
from esworkflow.enrich.prompt import SCHEMA, EnrichError, build_prompt, parse_answer
from esworkflow.graph import query
from esworkflow.timeutil import utc_now

GENERATOR = "es-enrich"
ATTEMPTS = 3


@dataclass
class EnrichReport:
    written: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)  # the note already says exactly this
    cached: list[str] = field(default_factory=list)  # answer from enrich_cache, no model call
    kept: list[str] = field(default_factory=list)  # a person edited the note
    failed: list[tuple[str, str]] = field(default_factory=list)
    calls: int = 0


def note_rel(node_id: str) -> str:
    return f"15-Symbols/{node_id}.md"


def command(ctx) -> list[str]:
    cmd = list(ctx.config.enrich_command)
    if cmd and Path(cmd[0]).name == "claude" and "--json-schema" not in cmd:
        cmd += ["--json-schema", json.dumps(SCHEMA)]
    return cmd


PAID_KEYS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")


def child_env(ctx) -> dict[str, str]:
    """The environment of the enrichment command. API key variables are removed unless
    `[enrich] allow_api_key = true`, so the Claude CLI uses the subscription login and never a
    pay-per-use key."""
    env = dict(os.environ)
    if not bool(ctx.config.section("enrich").get("allow_api_key", False)):
        for name in PAID_KEYS:
            env.pop(name, None)
    return env


def run_model(ctx, prompt: str) -> str:
    """Run the configured command with the prompt on stdin; its stdout."""
    cmd = command(ctx)
    if not cmd:
        raise EnrichError("[enrich] command is empty")
    with tempfile.TemporaryDirectory(prefix="es-enrich-") as folder:
        try:
            proc = subprocess.run(
                cmd,
                input=prompt,
                capture_output=True,
                text=True,
                cwd=folder,
                timeout=ctx.config.enrich_timeout,
                env=child_env(ctx),
            )
        except FileNotFoundError as exc:
            raise EnrichError(f"the enrichment command {cmd[0]!r} was not found") from exc
        except subprocess.TimeoutExpired as exc:
            raise EnrichError(f"the enrichment command timed out after {exc.timeout}s") from exc
    if proc.returncode != 0:
        raise EnrichError(
            f"the enrichment command exited with {proc.returncode}: "
            f"{(proc.stderr or proc.stdout)[:300]}"
        )
    return proc.stdout


def select_nodes(ctx, max_nodes: int) -> list[str]:
    """Flagged nodes first, then internal functions, methods and classes by number of callers.
    Code in test files is left out: its helpers have many callers (the tests) but describing
    them is not worth a model call."""
    flagged = [r[0] for r in ctx.conn.execute("SELECT node_id FROM flags ORDER BY node_id")]
    flagged = [n for n in flagged if query.node(ctx, n) is not None]
    rows = ctx.conn.execute(
        "SELECT nv.node_id, nv.path, (SELECT count(DISTINCT e.source) FROM edges e "
        "WHERE e.branch = nv.branch AND e.target = nv.node_id AND e.type = 'calls' "
        "AND e.valid_to IS NULL) AS c "
        "FROM node_versions nv JOIN nodes n ON n.id = nv.node_id WHERE nv.branch = ? "
        "AND nv.valid_to IS NULL AND n.kind IN ('function', 'method', 'class') "
        "ORDER BY c DESC, nv.node_id",
        (ctx.branch,),
    ).fetchall()
    ranked = [r[0] for r in rows if not query.is_test_file(r["path"])]
    ordered = list(dict.fromkeys([*flagged, *ranked]))
    return ordered[:max_nodes]


def _file_hash(data: bytes) -> str:
    return "sha1:" + hashlib.sha1(data).hexdigest()


def writable(ctx, rel: str) -> bool:
    """True when the note is missing, or es wrote it and nobody changed it since."""
    from esworkflow.vault.files import vault_dir

    path = vault_dir(ctx) / rel
    if not path.exists():
        return True
    row = ctx.conn.execute(
        "SELECT generated_by, generated_hash FROM docs WHERE path = ?", (rel,)
    ).fetchone()
    if row is None or row["generated_by"] not in ("es-skeleton", GENERATOR):
        return False
    return _file_hash(path.read_bytes()) == row["generated_hash"]


def render_note(ctx, node_id: str, answer: dict) -> tuple[dict, str]:
    from esworkflow.vault.skeleton import doc_id_for

    info = query.node(ctx, node_id)
    meta = {
        "schema": "vault/v1",
        "doc_id": doc_id_for("symbol", node_id),
        "type": "symbol",
        "anchors": {
            "node_ids": [node_id],
            "node_hashes": {node_id: info["content_hash"]},
            "base_commit": gitutil.head_sha(ctx.root),
        },
        "summary": answer["summary"],
        "contract": {"invariants": answer["invariants"], "side_effects": answer["side_effects"]},
        "generated_by": GENERATOR,
        "knowledge": {"status": "current", "confidence": "inferred"},
    }
    claims: list[tuple[str, str]] = [(answer["summary"], "inferred")]
    claims += [(f"Invariant: {inv}", "inferred") for inv in answer["invariants"]]
    claims.append((f"Side effects: {answer['side_effects']}", "inferred"))
    if answer["guardrail_hint"]:
        claims.append((f"Guardrail hint: {answer['guardrail_hint']}", "inferred"))
    claims += [(q, "question") for q in answer["open_questions"]]
    lines = [
        f"# {node_id}",
        "",
        f"Kind: {info['kind']} · File: `{info['path']}` lines "
        f"{info['start_line']}–{info['end_line']}",
        "",
        "Written by `es enrich` from the code alone. Every statement below is inferred; "
        "check it before relying on it.",
        "",
    ]
    for i, (text, label) in enumerate(claims, start=1):
        text = " ".join(text.replace("[", "(").replace("]", ")").split())
        lines.append(f"- {text} [{label}] ^c-{i:03d}")
    return meta, "\n".join(lines) + "\n"


def write_note(ctx, node_id: str, answer: dict) -> str:
    """Write the enriched note unless a person edited it: 'written', 'unchanged' (the file
    already holds exactly this text: no write, so its mtime and the sync stay quiet) or
    'kept'."""
    from esworkflow.vault import frontmatter
    from esworkflow.vault.files import vault_dir, write_atomic
    from esworkflow.vault.sync import sync_vault

    rel = note_rel(node_id)
    if not writable(ctx, rel):
        return "kept"
    meta, body = render_note(ctx, node_id, answer)
    text = frontmatter.dump(meta, body)
    path = vault_dir(ctx) / rel
    try:
        if path.read_bytes() == text.encode("utf-8"):
            return "unchanged"
    except OSError:
        pass
    write_atomic(path, text)
    anchors = meta["anchors"]
    with db.transaction(ctx.conn):
        ctx.conn.execute("DELETE FROM docs WHERE path = ? AND doc_id != ?", (rel, meta["doc_id"]))
        ctx.conn.execute(
            "INSERT INTO docs(doc_id, path, type, summary, node_ids, node_hashes, status, "
            "generated_by, generated_hash, last_verified) VALUES (?, ?, 'symbol', ?, ?, ?, "
            "'current', ?, ?, ?) ON CONFLICT(doc_id) DO UPDATE SET path = excluded.path, "
            "summary = excluded.summary, node_ids = excluded.node_ids, "
            "node_hashes = excluded.node_hashes, status = 'current', "
            "generated_by = excluded.generated_by, generated_hash = excluded.generated_hash, "
            "last_verified = excluded.last_verified, mtime = NULL",
            (
                meta["doc_id"],
                rel,
                meta["summary"],
                json.dumps(anchors["node_ids"]),
                json.dumps(anchors["node_hashes"]),
                GENERATOR,
                _file_hash(text.encode("utf-8")),
                utc_now(),
            ),
        )
    sync_vault(ctx, force=True, only=[rel])
    return "written"


def enrich_node(ctx, node_id: str, report: EnrichReport, runner=None) -> None:
    info = query.node(ctx, node_id)
    if info is None:
        report.failed.append((node_id, "unknown node"))
        return
    if not writable(ctx, note_rel(node_id)):
        report.kept.append(node_id)
        return
    version = ctx.config.enrich_prompt_version
    row = ctx.conn.execute(
        "SELECT result FROM enrich_cache WHERE content_hash = ? AND prompt_version = ?",
        (info["content_hash"], version),
    ).fetchone()
    if row is not None:
        answer = json.loads(row["result"])
        report.cached.append(node_id)
    else:
        prompt = build_prompt(ctx, node_id)
        last = "no attempt"
        answer = None
        for _ in range(ATTEMPTS):
            report.calls += 1
            try:
                answer = parse_answer((runner or run_model)(ctx, prompt))
                break
            except EnrichError as exc:
                last = str(exc)
        if answer is None:
            report.failed.append((node_id, last))
            return
        with db.transaction(ctx.conn):
            ctx.conn.execute(
                "INSERT OR REPLACE INTO enrich_cache(content_hash, prompt_version, result, "
                "created_at) VALUES (?, ?, ?, ?)",
                (info["content_hash"], version, json.dumps(answer), utc_now()),
            )
    status = write_note(ctx, node_id, answer)
    {"written": report.written, "unchanged": report.unchanged, "kept": report.kept}[status].append(
        node_id
    )


def run_enrich(
    ctx, *, max_nodes: int | None = None, node: str | None = None, runner=None
) -> EnrichReport:
    report = EnrichReport()
    nodes = [node] if node else select_nodes(ctx, max_nodes or ctx.config.enrich_max_nodes)
    for node_id in nodes:
        enrich_node(ctx, node_id, report, runner)
    return report


def run_enrich_job(ctx, target: str) -> None:
    """Background job: `all` or one node id. Raises when the node failed, so the worker retries."""
    report = run_enrich(ctx, node=None if target == "all" else target)
    if target != "all" and report.failed:
        raise EnrichError(report.failed[0][1])


def enrich_status(ctx) -> dict:
    total = ctx.conn.execute(
        "SELECT count(*) FROM node_versions nv JOIN nodes n ON n.id = nv.node_id WHERE "
        "nv.branch = ? AND nv.valid_to IS NULL AND n.kind IN ('function', 'method', 'class')",
        (ctx.branch,),
    ).fetchone()[0]
    enriched = ctx.conn.execute(
        "SELECT count(*) FROM docs WHERE generated_by = ?", (GENERATOR,)
    ).fetchone()[0]
    return {
        "enabled": ctx.config.enrich_enabled,
        "enriched_notes": enriched,
        "internal_nodes": total,
        "share": round(enriched / total, 3) if total else 0.0,
        "cache_entries": ctx.conn.execute("SELECT count(*) FROM enrich_cache").fetchone()[0],
        "command": command(ctx)[:1],
    }
