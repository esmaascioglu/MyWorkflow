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


def cache_key(ctx, key: str) -> str:
    """The `embed_cache.model_key` of a model: its config key plus a fingerprint of the server
    model name and the document prefix, so changing either never reuses old vectors."""
    import hashlib

    cfg = model_config(ctx, key)
    raw = f"{cfg['model']}\n{cfg.get('document_prefix') or ''}"
    return f"{key}#{hashlib.sha1(raw.encode('utf-8')).hexdigest()[:10]}"


def _fingerprint_key(key: str) -> str:
    return f"embed_fingerprint:{key}"


def changed(ctx, key: str) -> bool:
    """Whether the config now names another server model or document prefix than the one the
    stored vectors of `key` were made with."""
    model = get(ctx, key)
    if model is None:
        return False
    if model.server_model != str(model_config(ctx, key)["model"]):
        return True
    row = ctx.conn.execute(
        "SELECT value FROM meta WHERE key = ?", (_fingerprint_key(key),)
    ).fetchone()
    return row is not None and row[0] != cache_key(ctx, key)


def remember_fingerprint(ctx, key: str) -> None:
    with db.transaction(ctx.conn):
        ctx.conn.execute(
            "INSERT INTO meta(key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (_fingerprint_key(key), cache_key(ctx, key)),
        )


def reset(ctx, key: str) -> None:
    """Forget a model's vectors and registration (its embedding cache stays: it is keyed by
    the fingerprint, so old entries are simply never hit)."""
    model = get(ctx, key)
    if model is not None:
        store.drop_table(ctx.conn, model.table)
    with db.transaction(ctx.conn):
        ctx.conn.execute("DELETE FROM chunk_vectors WHERE model_key = ?", (key,))
        ctx.conn.execute("DELETE FROM embed_models WHERE model_key = ?", (key,))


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


ROLES = ("code", "text")
# Chunk kinds each role embeds. The code model also embeds mistakes and claims, so that natural
# language can be compared with code in one vector space (similar mistakes, outdated claims).
ROLE_KINDS = {
    "code": ("code", "mistake", "claim"),
    "text": ("note", "claim", "episode", "mistake"),
}
# Kinds each role answers in search.
SEARCH_KINDS = {"code": ("code",), "text": ("note", "claim", "episode", "mistake")}


def role_key(ctx, role: str) -> str:
    return ctx.config.embed_code if role == "code" else ctx.config.embed_text


def plan(ctx) -> dict[str, tuple[str, ...]]:
    """{model key: chunk kinds to embed} for the configured roles (one model may serve both)."""
    out: dict[str, set[str]] = {}
    for role, key in ctx.config.embed_roles.items():
        out.setdefault(key, set()).update(ROLE_KINDS[role])
    return {key: tuple(sorted(kinds)) for key, kinds in out.items()}


def active(ctx, role: str = "code") -> Model | None:
    """The model configured for the role, when it is registered (any status)."""
    key = role_key(ctx, role)
    return get(ctx, key) if key else None


def ready(ctx, role: str = "code") -> Model | None:
    """The model of the role when it is ready. While `es embed use` builds a new model the
    config still names the old one, so the old model keeps serving until the switch."""
    model = active(ctx, role)
    return model if model is not None and model.status == "ready" else None
