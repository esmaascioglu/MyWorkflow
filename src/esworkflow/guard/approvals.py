"""One-time approvals for red flags: `es approve <node or file>`. Clients that cannot show a
permission prompt (Codex) deny a red-flag edit and point the developer here.

Standard library only (the pre-edit hook reads approvals)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from esworkflow import db
from esworkflow.graph import query
from esworkflow.timeutil import utc_now


@dataclass(frozen=True)
class Approval:
    id: int
    target: str
    granted_at: str
    expires_at: str
    used_by_session: str | None
    used_at: str | None

    @property
    def active(self) -> bool:
        return self.used_at is None and self.expires_at > utc_now()


def _row(r) -> Approval:
    return Approval(
        r["id"], r["target"], r["granted_at"], r["expires_at"], r["used_by_session"], r["used_at"]
    )


def grant(ctx, target: str, minutes: int | None = None) -> Approval:
    target = target.strip()
    if query.node(ctx, target) is None and not query.nodes_in_file(ctx, target):
        raise query.UnknownTarget(target, query.suggest(ctx, target))
    minutes = int(minutes or ctx.config.approval_minutes)
    if minutes <= 0:
        raise ValueError("--minutes must be positive")
    now = datetime.now(UTC)
    expires = (now + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")
    with db.transaction(ctx.conn):
        cur = ctx.conn.execute(
            "INSERT INTO approvals(target, granted_at, expires_at) VALUES (?, ?, ?)",
            (target, utc_now(), expires),
        )
    row = ctx.conn.execute("SELECT * FROM approvals WHERE id = ?", (cur.lastrowid,)).fetchone()
    return _row(row)


def list_approvals(ctx, limit: int = 20) -> list[Approval]:
    rows = ctx.conn.execute("SELECT * FROM approvals ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [_row(r) for r in rows]


def use(ctx, session_id: str, targets: list[str]) -> str | None:
    """Use the oldest unused, unexpired approval for one of `targets`. Returns its target."""
    targets = [t for t in dict.fromkeys(targets) if t]
    if not targets:
        return None
    marks = ",".join("?" * len(targets))
    with db.transaction(ctx.conn):
        row = ctx.conn.execute(
            f"SELECT id, target FROM approvals WHERE used_at IS NULL AND expires_at > ? "
            f"AND target IN ({marks}) ORDER BY id LIMIT 1",
            (utc_now(), *targets),
        ).fetchone()
        if row is None:
            return None
        ctx.conn.execute(
            "UPDATE approvals SET used_by_session = ?, used_at = ? WHERE id = ?",
            (session_id, utc_now(), row["id"]),
        )
    return row["target"]
