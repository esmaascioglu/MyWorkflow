"""`es bench embed`: choose an embedding model on your own code.

For each model: embed the code chunks of the current branch into a temporary table (the
embedding cache is used and filled), then run every eval query in three modes: `fts` (once,
shared), `vec` and `hybrid` (the same ranking as `locate`). Metrics: Recall@k, MRR, query
latency, indexing throughput, index size and, for hosted models, cost.
"""

from __future__ import annotations

import json
import statistics
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from esworkflow import db
from esworkflow.embed import models, pipeline, store
from esworkflow.graph import query as gquery
from esworkflow.search.fts import search_chunks
from esworkflow.search.hybrid import LIST_SIZE, rank
from esworkflow.tokens import tokens

TEMPLATE = [
    {"query": "where is the offer price capped?", "relevant": ["pkg.module.function_name"]},
    {"query": "which code checks the user's permissions?", "relevant": ["pkg.auth.check"]},
    {"query": "how is the cache invalidated?", "relevant": ["pkg.cache.Cache.invalidate"]},
    {"query": "where do incoming requests get validated?", "relevant": ["pkg.api.validate"]},
    {"query": "what computes the monthly total?", "relevant": ["pkg.billing.monthly_total"]},
]


@dataclass
class ModeResult:
    recall: dict[int, float] = field(default_factory=dict)
    mrr: float = 0.0
    p50_ms: float = 0.0
    p95_ms: float = 0.0
    ranks: list[int | None] = field(default_factory=list)  # first relevant rank per query


@dataclass
class ModelResult:
    key: str
    server_model: str
    dim: int = 0
    chunks: int = 0
    embedded: int = 0  # cache misses
    cache_hits: int = 0
    throughput: float = 0.0  # chunks per second, misses only
    index_bytes: int = 0
    cost_per_1k_chunks: float | None = None
    modes: dict[str, ModeResult] = field(default_factory=dict)
    error: str | None = None


@dataclass
class BenchResult:
    queries: list[dict]
    skipped: list[str]
    ks: tuple[int, ...]
    fts: ModeResult
    models: list[ModelResult]
    report_path: Path | None = None
    role: str = "code"


def evals_path(ctx) -> Path:
    return ctx.brain / "evals" / "retrieval.jsonl"


def write_template(ctx, path: Path | None = None) -> Path:
    path = path or evals_path(ctx)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        raise FileExistsError(f"{path} exists; it was not overwritten")
    path.write_text("".join(json.dumps(q) + "\n" for q in TEMPLATE), encoding="utf-8")
    return path


def load_set(ctx, path: Path) -> tuple[list[dict], list[str]]:
    queries, skipped = [], []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        try:
            item = json.loads(line)
            question = str(item["query"]).strip()
            relevant = [str(r) for r in item["relevant"]]
        except (ValueError, KeyError, TypeError) as exc:
            skipped.append(f"line {number}: not a valid entry ({exc})")
            continue
        unknown = [r for r in relevant if gquery.node(ctx, r) is None]
        if unknown:
            skipped.append(f"line {number}: unknown node ids {', '.join(unknown)}")
            continue
        queries.append({"query": question, "relevant": relevant})
    return queries, skipped


def _nodes(ranked) -> list[str]:
    return [r.key for r in ranked if ":" not in r.key]


def _score(mode: ModeResult, relevant: list[str], nodes: list[str], ks) -> None:
    rank_found = next((i for i, n in enumerate(nodes[:LIST_SIZE], start=1) if n in relevant), None)
    mode.ranks.append(rank_found)


def _finish(mode: ModeResult, ks, latencies: list[float]) -> None:
    n = len(mode.ranks) or 1
    for k in ks:
        mode.recall[k] = sum(1 for r in mode.ranks if r is not None and r <= k) / n
    mode.mrr = sum(1 / r for r in mode.ranks if r is not None) / n
    if latencies:
        ordered = sorted(latencies)
        mode.p50_ms = statistics.median(ordered)
        mode.p95_ms = ordered[max(0, round(0.95 * len(ordered)) - 1)]


def _rows(ctx, kinds: tuple[str, ...]) -> list:
    marks = ",".join("?" * len(kinds))
    return ctx.conn.execute(
        f"SELECT id, kind, path, branch, content_hash, text FROM chunks WHERE kind IN ({marks}) "
        f"AND (branch = ? OR branch = '') ORDER BY id",
        (*kinds, ctx.branch),
    ).fetchall()


def _embed_into(ctx, key: str, client, table: str, rows, result: ModelResult) -> None:
    from esworkflow.embed import models

    ckey = models.cache_key(ctx, key)
    misses = []
    with db.transaction(ctx.conn):
        for row in rows:
            hit = ctx.conn.execute(
                "SELECT embedding FROM embed_cache WHERE content_hash = ? AND model_key = ?",
                (row["content_hash"], ckey),
            ).fetchone()
            if hit is not None and len(pipeline.unpack(hit[0])) == result.dim:
                store.upsert(
                    ctx.conn,
                    table,
                    row["id"],
                    pipeline.unpack(hit[0]),
                    row["kind"],
                    row["branch"],
                    "",
                )
                result.cache_hits += 1
            else:
                misses.append(row)
    spent = 0.0
    batch = ctx.config.embed_batch_size
    for i in range(0, len(misses), batch):
        part = misses[i : i + batch]
        started = time.perf_counter()
        vectors = client.embed([r["text"] for r in part])
        spent += time.perf_counter() - started
        with db.transaction(ctx.conn):
            for row, vector in zip(part, vectors, strict=True):
                ctx.conn.execute(
                    "INSERT OR IGNORE INTO embed_cache(content_hash, model_key, embedding, "
                    "created_at) VALUES (?, ?, ?, ?)",
                    (
                        row["content_hash"],
                        ckey,
                        pipeline.pack(vector),
                        datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    ),
                )
                store.upsert(ctx.conn, table, row["id"], vector, row["kind"], row["branch"], "")
    result.embedded = len(misses)
    result.throughput = len(misses) / spent if spent > 0 else 0.0


def run_bench(
    ctx,
    model_keys: list[str],
    set_path: Path | None = None,
    ks: tuple[int, ...] = (5, 10),
    *,
    keep: bool = False,
    clients: dict | None = None,
    role: str = "code",
) -> BenchResult:
    from esworkflow.embed.models import SEARCH_KINDS

    if role not in SEARCH_KINDS:
        raise ValueError("role must be code or text")
    kinds = SEARCH_KINDS[role]
    from esworkflow.embed.chunks import ensure_current

    ensure_current(ctx)  # benchmark the chunks the index would build now
    store.enable(ctx.conn)
    set_path = set_path or evals_path(ctx)
    queries, skipped = load_set(ctx, set_path)
    if not queries:
        raise ValueError(f"no usable queries in {set_path}")

    fts = ModeResult()
    keyword_lists, fts_ms = [], []
    for q in queries:
        started = time.perf_counter()
        keyword = search_chunks(ctx, q["query"], LIST_SIZE, list(kinds))
        nodes = _nodes(rank(ctx, keyword, []))
        fts_ms.append((time.perf_counter() - started) * 1000)
        keyword_lists.append(keyword)
        _score(fts, q["relevant"], nodes, ks)
    _finish(fts, ks, fts_ms)

    rows = _rows(ctx, kinds)
    results = []
    for key in model_keys:
        cfg = models.model_config(ctx, key)
        sendable = [r for r in rows if pipeline.allowed(cfg, r)]  # hosted: allow_paths only
        result = ModelResult(key=key, server_model=str(cfg["model"]), chunks=len(sendable))
        results.append(result)
        client = (clients or {}).get(key) or models.client_for(ctx, key)
        table = store.table_name(key, "bench")
        try:
            result.dim = client.probe()
            store.drop_table(ctx.conn, table)
            store.ensure_table(ctx.conn, key, result.dim, prefix="bench")
            _embed_into(ctx, key, client, table, sendable, result)
            result.index_bytes = result.dim * 4 * len(sendable)
            price = cfg.get("price_per_1m_tokens")
            if str(cfg.get("kind") or "local") == "hosted" and price is not None and sendable:
                avg = sum(tokens(r["text"]) for r in sendable) / len(sendable)
                result.cost_per_1k_chunks = float(price) * avg * 1000 / 1_000_000
            vec, hyb = ModeResult(), ModeResult()
            vec_ms, hyb_ms = [], []
            for q, keyword in zip(queries, keyword_lists, strict=True):
                started = time.perf_counter()
                qvec = client.embed([q["query"]], as_query=True)[0]
                hits: list[tuple[float, int]] = []
                for kind in kinds:
                    hits += [
                        (d, cid)
                        for cid, d in store.knn(
                            ctx.conn, table, qvec, LIST_SIZE, kind, [ctx.branch, ""]
                        )
                    ]
                found = [cid for _, cid in sorted(hits)[:LIST_SIZE]]
                vec_nodes = _nodes(rank(ctx, [], found))
                vec_ms.append((time.perf_counter() - started) * 1000)
                _score(vec, q["relevant"], vec_nodes, ks)
                started = time.perf_counter()
                hyb_nodes = _nodes(rank(ctx, keyword, found))
                hyb_ms.append(vec_ms[-1] + (time.perf_counter() - started) * 1000)
                _score(hyb, q["relevant"], hyb_nodes, ks)
            _finish(vec, ks, vec_ms)
            _finish(hyb, ks, hyb_ms)
            result.modes = {"vec": vec, "hybrid": hyb}
        except Exception as exc:  # noqa: BLE001 - one model's failure does not stop the others
            result.error = f"{type(exc).__name__}: {exc}"
        finally:
            if not keep:
                store.drop_table(ctx.conn, table)
    bench = BenchResult(queries, skipped, tuple(ks), fts, results, role=role)
    bench.report_path = write_report(ctx, bench)
    write_latest(ctx, bench)
    return bench


LATEST = "latest.json"


def _mode_dict(mode: ModeResult) -> dict:
    return {
        "recall": {str(k): round(v, 4) for k, v in mode.recall.items()},
        "mrr": round(mode.mrr, 4),
        "p50_ms": round(mode.p50_ms, 1),
        "p95_ms": round(mode.p95_ms, 1),
    }


def write_latest(ctx, bench: BenchResult) -> Path:
    """`.es/vault/_bench/latest.json`: the newest result of each role, for `es report`."""
    from esworkflow.vault.files import vault_dir, write_atomic

    path = vault_dir(ctx) / "_bench" / LATEST
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        data = data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        data = {}
    data[bench.role] = {
        "date": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "branch": ctx.branch,
        "queries": len(bench.queries),
        "ks": list(bench.ks),
        "fts": _mode_dict(bench.fts),
        "models": [
            {"key": m.key, "error": m.error, **{n: _mode_dict(r) for n, r in m.modes.items()}}
            for m in bench.models
        ],
    }
    write_atomic(path, json.dumps(data, indent=2) + "\n")
    return path


def read_latest(ctx) -> dict:
    from esworkflow.vault.files import vault_dir

    try:
        data = json.loads((vault_dir(ctx) / "_bench" / LATEST).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def table_lines(bench: BenchResult) -> list[str]:
    ks = bench.ks
    head = [
        "model",
        "mode",
        *[f"R@{k}" for k in ks],
        "MRR",
        "p50 ms",
        "p95 ms",
        "chunks/s",
        "index",
        "cost/1k",
    ]
    lines = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]

    def row(model, mode_name, mode, extra):
        cells = [
            model,
            mode_name,
            *[f"{mode.recall.get(k, 0):.2f}" for k in ks],
            f"{mode.mrr:.3f}",
            f"{mode.p50_ms:.1f}",
            f"{mode.p95_ms:.1f}",
            *extra,
        ]
        lines.append("| " + " | ".join(cells) + " |")

    row("-", "fts", bench.fts, ["-", "-", "-"])
    for m in bench.models:
        if m.error:
            lines.append(f"| {m.key} | error | {m.error} |")
            continue
        size = f"~{m.index_bytes / 1024:.0f} KiB (est.)"
        cost = f"{m.cost_per_1k_chunks:.4f}" if m.cost_per_1k_chunks is not None else "-"
        for name in ("vec", "hybrid"):
            speed = f"{m.throughput:.1f}" if m.embedded else "cached"  # nothing was timed
            row(m.key, name, m.modes[name], [speed, size, cost])
    return lines


def write_report(ctx, bench: BenchResult) -> Path:
    from esworkflow.vault.files import vault_dir, write_atomic

    now = datetime.now(UTC)
    path = vault_dir(ctx) / "_bench" / f"{now.strftime('%Y-%m-%d')}-embed-{bench.role}.md"
    lines = [
        "# Embedding benchmark",
        "",
        f"Date: {now.strftime('%Y-%m-%dT%H:%M:%SZ')} · Role: {bench.role} · "
        f"Branch: `{ctx.branch}` · "
        f"Queries: {len(bench.queries)} · Skipped lines: {len(bench.skipped)}",
        "",
        "## Configuration",
        "",
    ]
    for m in bench.models:
        lines.append(
            f"- `{m.key}`: model `{m.server_model}`, dimension {m.dim}, "
            f"{m.chunks} code chunks ({m.embedded} embedded, {m.cache_hits} from cache)"
        )
    lines += [
        "",
        "## Results",
        "",
        *table_lines(bench),
        "",
        "Index size is an estimate: dimension × 4 bytes × vectors.",
        "",
    ]
    for m in bench.models:
        if m.error or "hybrid" not in m.modes:
            continue
        ranks = m.modes["hybrid"].ranks
        worst = sorted(range(len(ranks)), key=lambda i: -(ranks[i] or 10_000))[:10]
        lines += [f"## Worst queries for `{m.key}` (hybrid)", ""]
        for i in worst:
            shown = ranks[i] if ranks[i] is not None else "not in top 30"
            lines.append(f"- rank {shown}: {bench.queries[i]['query']}")
        lines.append("")
    if bench.skipped:
        lines += ["## Skipped eval lines", "", *[f"- {s}" for s in bench.skipped], ""]
    write_atomic(path, "\n".join(lines))
    return path
