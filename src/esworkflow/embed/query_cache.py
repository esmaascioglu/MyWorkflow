"""Embeddings of search queries, so a repeated `locate` does not wait for the model.

The key is the sha1 of the normalized query (lowercase, single spaces) and a model key that
includes a fingerprint of the server model and the query prefix: changing either never reuses
an old vector. The 1,000 most recently used rows are kept. Derived data: `es index --rebuild
--drop-caches` clears it.
"""

from __future__ import annotations

import hashlib

from esworkflow import db
from esworkflow.timeutil import utc_now

MAX_ROWS = 1000


def normalize(query: str) -> str:
    return " ".join(query.lower().split())


def query_hash(query: str) -> str:
    return hashlib.sha1(normalize(query).encode("utf-8")).hexdigest()


def model_key(ctx, key: str) -> str:
    from esworkflow.embed.models import model_config

    cfg = model_config(ctx, key)
    raw = f"{cfg['model']}\n{cfg.get('query_prefix') or ''}"
    return f"{key}#{hashlib.sha1(raw.encode('utf-8')).hexdigest()[:10]}"


def get(ctx, key: str, query: str) -> list[float] | None:
    from esworkflow.embed.pipeline import unpack

    mkey, qhash = model_key(ctx, key), query_hash(query)
    row = ctx.conn.execute(
        "SELECT embedding FROM query_cache WHERE query_hash = ? AND model_key = ?", (qhash, mkey)
    ).fetchone()
    if row is None:
        return None
    with db.transaction(ctx.conn):
        ctx.conn.execute(
            "UPDATE query_cache SET used_at = ? WHERE query_hash = ? AND model_key = ?",
            (utc_now(), qhash, mkey),
        )
    return unpack(row["embedding"])


def put(ctx, key: str, query: str, vector: list[float]) -> None:
    from esworkflow.embed.pipeline import pack

    with db.transaction(ctx.conn):
        ctx.conn.execute(
            "INSERT INTO query_cache(query_hash, model_key, embedding, used_at) "
            "VALUES (?, ?, ?, ?) ON CONFLICT(query_hash, model_key) DO UPDATE SET "
            "embedding = excluded.embedding, used_at = excluded.used_at",
            (query_hash(query), model_key(ctx, key), pack(vector), utc_now()),
        )
        ctx.conn.execute(
            "DELETE FROM query_cache WHERE rowid NOT IN (SELECT rowid FROM query_cache "
            "ORDER BY used_at DESC, rowid DESC LIMIT ?)",
            (MAX_ROWS,),
        )
