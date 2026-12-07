"""The model registry: models from `[embed.models.<key>]` and their vector tables."""

from __future__ import annotations

from dataclasses import dataclass

from esworkflow import db
from esworkflow.embed import store
from esworkflow.timeutil import utc_now


class ModelError(ValueError):
    pass


@dataclass(frozen=True)
class Model:
    key: str
    server_model: str
    dim: int
    table: str
    status: str  # building | ready


def model_config(ctx, key: str) -> dict:
    models = ctx.config.embed_models
    if key not in models:
        known = ", ".join(sorted(models)) or "none"
        raise ModelError(f"no model {key!r} under [embed.models] in config.toml (known: {known})")
    cfg = dict(models[key])
    if not cfg.get("base_url") or not cfg.get("model"):
        raise ModelError(f"[embed.models.{key}] needs base_url and model")
    return cfg


def client_for(ctx, key: str):
    from esworkflow.embed.client import EmbedClient

    return EmbedClient(
        model_config(ctx, key),
        batch_size=ctx.config.embed_batch_size,
        timeout=ctx.config.embed_timeout,
    )


def get(ctx, key: str) -> Model | None:
    row = ctx.conn.execute("SELECT * FROM embed_models WHERE model_key = ?", (key,)).fetchone()
    if row is None:
        return None
    return Model(
        row["model_key"], row["server_model"], row["dim"], row["table_name"], row["status"]
    )


def register(ctx, key: str, dim: int, status: str = "building") -> Model:
    """Record the model and create its vector table (dimension from `probe`)."""
    cfg = model_config(ctx, key)
    existing = get(ctx, key)
    if existing is not None and existing.dim != dim:
        store.drop_table(ctx.conn, existing.table)  # vectors of different sizes never mix
        with db.transaction(ctx.conn):
            ctx.conn.execute("DELETE FROM chunk_vectors WHERE model_key = ?", (key,))
    table = store.ensure_table(ctx.conn, key, dim)
    with db.transaction(ctx.conn):
        ctx.conn.execute(
            "INSERT INTO embed_models(model_key, server_model, dim, table_name, status, "
            "created_at) VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(model_key) DO UPDATE SET "
            "server_model = excluded.server_model, dim = excluded.dim, "
            "table_name = excluded.table_name, status = CASE WHEN embed_models.dim = "
            "excluded.dim THEN embed_models.status ELSE excluded.status END",
            (key, cfg["model"], dim, table, status, utc_now()),
        )
    return get(ctx, key)  # type: ignore[return-value]


def set_status(ctx, key: str, status: str) -> None:
    with db.transaction(ctx.conn):
        ctx.conn.execute("UPDATE embed_models SET status = ? WHERE model_key = ?", (status, key))


def active(ctx) -> Model | None:
    """The active model when it is registered (any status)."""
    key = ctx.config.embed_active
    return get(ctx, key) if key else None


def ready(ctx) -> Model | None:
    """The model `locate` may use: the active one when it is ready, else the newest ready one
    (the old model keeps serving while a new one builds)."""
    model = active(ctx)
    if model is not None and model.status == "ready":
        return model
    row = ctx.conn.execute(
        "SELECT model_key FROM embed_models WHERE status = 'ready' ORDER BY created_at DESC LIMIT 1"
    ).fetchone()
    return get(ctx, row[0]) if row else None
