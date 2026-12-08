"""Hard rules. Kind `path` is checked on every edit; kind `review` lists invariants for the
review; kind `test` names a test command that must pass (run by `es check`, the pre-commit hook
and the agent during the review, never by a hook). Standard library only (used by hooks)."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

from esworkflow import db, globs, paths
from esworkflow.timeutil import utc_now

CHECK_KINDS = ("path", "test", "review")
SEVERITIES = ("block", "warn")
TEST_TIMEOUT = 300


class RuleError(ValueError):
    pass


@dataclass(frozen=True)
class RuleHit:
    rule_id: str
    text: str
    severity: str
    path: str  # the path as checked (repo-relative, or absolute when outside)

    @property
    def message(self) -> str:
        return f"{self.rule_id}: {self.text}"


def _real(path: Path) -> Path:
    return Path(os.path.realpath(path))


def _inside(path: Path, folder: Path) -> bool:
    try:
        path.relative_to(folder)
        return True
    except ValueError:
        return False


def path_rules(ctx) -> list[dict]:
    rows = ctx.conn.execute(
        "SELECT id, text, spec, severity FROM rules WHERE check_kind = 'path' AND active = 1 "
        "ORDER BY id"
    ).fetchall()
    out = []
    for r in rows:
        try:
            spec = json.loads(r["spec"] or "{}")
        except json.JSONDecodeError:
            spec = {}
        out.append({"id": r["id"], "text": r["text"], "spec": spec, "severity": r["severity"]})
    return out


def check_path_all(ctx, rel_path_or_abs: str, *, cwd: Path | None = None) -> list[RuleHit]:
    """Every active path rule that the path breaks, in rule id order."""
    raw = Path(rel_path_or_abs)
    absolute = _real(raw if raw.is_absolute() else Path(cwd or ctx.root) / raw)
    root = _real(ctx.root)
    brain = _real(ctx.brain)
    rules = path_rules(ctx)
    hits: list[RuleHit] = []
    outside = not _inside(absolute, root)
    if _inside(absolute, brain):
        inner = absolute.relative_to(brain).as_posix()
        rel = paths.BRAIN_NAME if inner == "." else f"{paths.BRAIN_NAME}/{inner}"
    elif outside:
        rel = absolute.as_posix()
    else:
        rel = absolute.relative_to(root).as_posix()
    for rule in rules:
        spec = rule["spec"]
        broken = False
        if spec.get("outside_repo") and outside and not _inside(absolute, brain):
            broken = True
        patterns = spec.get("deny_write") or []
        if patterns and (not outside or _inside(absolute, brain)):
            broken = broken or globs.match_any(rel, patterns)
        if broken:
            hits.append(RuleHit(rule["id"], rule["text"], rule["severity"], rel))
    return hits


def check_path(ctx, rel_path_or_abs: str, *, cwd: Path | None = None) -> RuleHit | None:
    """The first blocking rule that the path breaks, or None."""
    for hit in check_path_all(ctx, rel_path_or_abs, cwd=cwd):
        if hit.severity == "block":
            return hit
    return None


def _next_id(ctx) -> str:
    rows = ctx.conn.execute("SELECT id FROM rules WHERE id LIKE 'r-%'").fetchall()
    numbers = [int(r["id"][2:]) for r in rows if r["id"][2:].isdigit()]
    return f"r-{(max(numbers, default=-1) + 1):03d}"


def add_rule(
    ctx,
    text: str,
    check_kind: str,
    spec: dict,
    severity: str = "block",
    *,
    promoted_from_lesson: str | None = None,
) -> str:
    if check_kind not in CHECK_KINDS:
        raise RuleError(f"unknown rule kind {check_kind!r}")
    if severity not in SEVERITIES:
        raise RuleError(f"unknown severity {severity!r}")
    if not text or not text.strip():
        raise RuleError("a rule needs a text")
    if check_kind == "path" and not spec.get("deny_write"):
        raise RuleError("a path rule needs at least one deny_write glob")
    if check_kind == "review" and not isinstance(spec.get("nodes", []), list):
        raise RuleError("a review rule needs a list of node ids in spec.nodes")
    if check_kind == "test":
        spec = validate_test_spec(spec)
    with db.transaction(ctx.conn):
        rule_id = _next_id(ctx)
        ctx.conn.execute(
            "INSERT INTO rules(id, text, check_kind, spec, severity, active, built_in, "
            "promoted_from_lesson, created_at) VALUES (?, ?, ?, ?, ?, 1, 0, ?, ?)",
            (
                rule_id,
                text.strip(),
                check_kind,
                json.dumps(spec),
                severity,
                promoted_from_lesson,
                utc_now(),
            ),
        )
    _invalidate_cards(ctx)
    return rule_id


def validate_test_spec(spec: dict) -> dict:
    """Validate and normalize the spec of a test rule."""
    command = spec.get("command")
    if (
        not isinstance(command, list)
        or not command
        or not all(isinstance(a, str) and a for a in command)
    ):
        raise RuleError("a test rule needs a command: a non-empty list of arguments")
    cwd = str(spec.get("cwd") or ".").strip() or "."
    parts = Path(cwd).parts
    if Path(cwd).is_absolute() or ".." in parts:
        raise RuleError(
            "cwd of a test rule is a folder inside the repository (no .., not absolute)"
        )
    out = {"command": command, "cwd": Path(cwd).as_posix()}
    for key in ("paths", "nodes"):
        value = spec.get(key) or []
        if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):
            raise RuleError(f"{key} of a test rule is a list of strings")
        out[key] = value
    timeout = spec.get("timeout_seconds", TEST_TIMEOUT)
    if not isinstance(timeout, int | float) or timeout <= 0:
        raise RuleError("timeout_seconds of a test rule is a positive number")
    out["timeout_seconds"] = timeout
    return out


def active_test_rules(ctx) -> list[dict]:
    """Active test rules with their parsed spec, in rule id order."""
    out = []
    for r in ctx.conn.execute(
        "SELECT id, text, spec, severity FROM rules WHERE check_kind = 'test' AND active = 1 "
        "ORDER BY id"
    ):
        try:
            spec = json.loads(r["spec"] or "{}")
        except json.JSONDecodeError:
            continue
        if isinstance(spec, dict) and spec.get("command"):
            out.append({"id": r["id"], "text": r["text"], "spec": spec, "severity": r["severity"]})
    return out


def rule_applies(rule: dict, files, nodes, ancestors_of) -> bool:
    """A rule applies when a changed file matches one of its `paths`, or a changed node is one
    of its `nodes` or contained in one. A rule with neither applies to every change (but there
    must be a change). `ancestors_of(node_id)` gives the containing nodes."""
    files, nodes = list(files), list(nodes)
    if not files and not nodes:
        return False
    spec = rule["spec"]
    patterns, bound = spec.get("paths") or [], set(spec.get("nodes") or [])
    if not patterns and not bound:
        return True
    if patterns and any(globs.match_any(f, patterns) for f in files):
        return True
    return bool(bound) and any(n in bound or bound & set(ancestors_of(n)) for n in nodes)


def _invalidate_cards(ctx) -> None:
    from esworkflow.cards import cache

    cache.invalidate_all(ctx)


def remove_rule(ctx, rule_id: str) -> None:
    row = ctx.conn.execute("SELECT built_in FROM rules WHERE id = ?", (rule_id,)).fetchone()
    if row is None:
        raise RuleError(f"no rule {rule_id}")
    if row["built_in"]:
        raise RuleError(f"{rule_id} is a built-in rule and cannot be removed")
    with db.transaction(ctx.conn):
        ctx.conn.execute("DELETE FROM rules WHERE id = ? AND built_in = 0", (rule_id,))
    _invalidate_cards(ctx)


def list_rules(ctx) -> list[dict]:
    rows = ctx.conn.execute(
        "SELECT id, text, check_kind, spec, severity, active, built_in FROM rules ORDER BY id"
    ).fetchall()
    return [dict(r) for r in rows]
