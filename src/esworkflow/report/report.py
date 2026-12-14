"""`es report`: agent quality, guardrail quality, retrieval and memory, by ISO week and provider.

Every row is put in the group of its session (the ISO week the session started in, and its
provider). Rows without a known session use their own time and provider. A rate is stored as
numerator, denominator and value; the value is None (shown as `n/a`) when the denominator is 0.
"""

from __future__ import annotations

import json
import math
import statistics
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from esworkflow import db

TS = "%Y-%m-%dT%H:%M:%SZ"
ESCAPED = ("user", "reviewer", "ci")
APPROVAL_WINDOW_S = 120
BASELINE_KEY = "report_baseline"
TOTAL = "total"
UNKNOWN = "unknown"


# ---- small helpers -----------------------------------------------------------------------


def parse_ts(value: str | None) -> datetime | None:
    try:
        return datetime.strptime(value or "", TS).replace(tzinfo=UTC)
    except ValueError:
        return None


def iso_week(moment: datetime) -> str:
    year, week, _ = moment.isocalendar()
    return f"{year}-W{week:02d}"


def window_weeks(now: datetime, weeks: int) -> list[str]:
    """The last `weeks` ISO weeks, oldest first, ending with the week of `now`."""
    return [iso_week(now - timedelta(days=7 * i)) for i in reversed(range(weeks))]


def rate(num: int | float, den: int | float, scale: float = 1.0) -> dict:
    value = round(num / den * scale, 4) if den else None
    return {"num": num, "den": den, "value": value}


def percentile(values: list[float], p: float) -> float | None:
    """Nearest-rank percentile; None for no values."""
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(0, math.ceil(p * len(ordered)) - 1)]


def median(values: list[float]) -> float | None:
    return statistics.median(values) if values else None


def _nodes(text: str | None) -> set[str]:
    try:
        value = json.loads(text or "[]")
    except ValueError:
        return set()
    return {str(v) for v in value} if isinstance(value, list) else set()


# ---- loading -----------------------------------------------------------------------------


@dataclass
class Data:
    """The rows of the report window, each tagged with its group (week, provider)."""

    sessions: dict[str, tuple[str, str]] = field(default_factory=dict)  # id -> group
    changes: list[dict] = field(default_factory=list)
    mistakes: list[dict] = field(default_factory=list)
    reviews: dict[str, str | None] = field(default_factory=dict)  # session -> submitted_at
    hooks: list[dict] = field(default_factory=list)
    approvals: list[dict] = field(default_factory=list)
    cards: list[dict] = field(default_factory=list)
    tools: list[dict] = field(default_factory=list)
    repeats: set[str] = field(default_factory=set)  # mistake ids with an earlier same lesson
    changes_at: dict = field(default_factory=lambda: defaultdict(list))  # (sid, node) -> times


def _session_groups(ctx) -> dict[str, tuple[str, str]]:
    out = {}
    for r in ctx.conn.execute("SELECT id, provider, started_at FROM sessions"):
        moment = parse_ts(r["started_at"])
        if moment is not None:
            out[r["id"]] = (iso_week(moment), r["provider"] or UNKNOWN)
    return out


def load(ctx, weeks: list[str], provider: str | None) -> Data:
    all_groups = _session_groups(ctx)
    wanted = set(weeks)

    def keep(group: tuple[str, str] | None) -> bool:
        return group is not None and group[0] in wanted and provider in (None, group[1])

    def group_of(session_id, created_at, own_provider) -> tuple[str, str] | None:
        if session_id in all_groups:
            return all_groups[session_id]
        moment = parse_ts(created_at)
        return (iso_week(moment), own_provider or UNKNOWN) if moment else None

    data = Data(sessions={s: g for s, g in all_groups.items() if keep(g)})
    conn = ctx.conn
    for r in conn.execute("SELECT DISTINCT session_id, node_id FROM session_changes"):
        if r["session_id"] in data.sessions:
            data.changes.append({**dict(r), "group": data.sessions[r["session_id"]]})
    for r in conn.execute("SELECT session_id, node_id, created_at FROM session_changes"):
        if r["session_id"] in data.sessions:
            data.changes_at[(r["session_id"], r["node_id"])].append(r["created_at"])
    seen_lessons: set[str] = set()
    for r in conn.execute("SELECT * FROM mistakes ORDER BY created_at, id"):
        if r["lesson_id"]:
            if r["lesson_id"] in seen_lessons:
                data.repeats.add(r["id"])
            seen_lessons.add(r["lesson_id"])
        group = group_of(r["session_id"], r["created_at"], r["provider"])
        if keep(group):
            data.mistakes.append({**dict(r), "group": group})
    for r in conn.execute("SELECT session_id, submitted_at FROM reviews"):
        if r["session_id"] in data.sessions:
            data.reviews[r["session_id"]] = r["submitted_at"]
    for r in conn.execute("SELECT * FROM hook_log ORDER BY id"):
        group = group_of(r["session_id"], r["created_at"], r["provider"])
        if keep(group):
            data.hooks.append({**dict(r), "group": group, "nodes": _nodes(r["node_ids"])})
    for r in conn.execute("SELECT * FROM approvals WHERE used_by_session IS NOT NULL"):
        if r["used_by_session"] in data.sessions:
            data.approvals.append({**dict(r), "group": data.sessions[r["used_by_session"]]})
    for r in conn.execute("SELECT session_id, node_id, detail, tokens, sent_at FROM session_cards"):
        if r["session_id"] in data.sessions:
            data.cards.append({**dict(r), "group": data.sessions[r["session_id"]]})
    for r in conn.execute("SELECT session_id, node_ids, created_at FROM tool_log"):
        if r["session_id"] in data.sessions:
            data.tools.append({**dict(r), "nodes": _nodes(r["node_ids"])})
    return data


# ---- metrics -----------------------------------------------------------------------------


def _card_used(card: dict, changes_at: dict, tools_by_session: dict) -> bool:
    """A sent card counts as used when the same session later changed the node or named it in
    a brain tool call."""
    since = card["sent_at"] or ""
    for created in changes_at.get((card["session_id"], card["node_id"]), []):
        if created >= since:
            return True
    for tool in tools_by_session.get(card["session_id"], []):
        if card["node_id"] in tool["nodes"] and (tool["created_at"] or "") >= since:
            return True
    return False


def _stops(hooks: list[dict]) -> list[dict]:
    """Pre-edit stops caused by a flag. A path rule stop names no node."""
    return [
        h
        for h in hooks
        if h["event"] == "pre-edit" and h["decision"] in ("ask", "deny") and h["nodes"]
    ]


def _approved_asks(asks: list[dict], hooks: list[dict]) -> int:
    """Asks followed, in the same session within 120 s, by a post-edit on an overlapping node:
    the developer allowed the edit."""
    posts = defaultdict(list)
    for h in hooks:
        if h["event"] == "post-edit" and h["session_id"]:
            posts[h["session_id"]].append(h)
    approved = 0
    for ask in asks:
        start = parse_ts(ask["created_at"])
        if start is None:
            continue
        end = start + timedelta(seconds=APPROVAL_WINDOW_S)
        for post in posts.get(ask["session_id"], []):
            moment = parse_ts(post["created_at"])
            if moment and start <= moment <= end and post["nodes"] & ask["nodes"]:
                approved += 1
                break
    return approved


def agent_metrics(data: Data, in_group) -> dict:
    sessions = [s for s, g in data.sessions.items() if in_group(g)]
    changes = [c for c in data.changes if in_group(c["group"])]
    changed_sessions = {c["session_id"] for c in changes}
    mistakes = [m for m in data.mistakes if in_group(m["group"])]
    escaped = sum(1 for m in mistakes if m["detected_by"] in ESCAPED)
    self_caught = sum(1 for m in mistakes if m["detected_by"] == "self")
    repeats = sum(1 for m in mistakes if m["id"] in data.repeats)
    reviewed = sum(1 for s in changed_sessions if data.reviews.get(s))
    return {
        "sessions": len(sessions),
        "sessions_changed_code": len(changed_sessions),
        "changed_nodes": len(changes),
        "mistakes": len(mistakes),
        "mistakes_by_kind": dict(sorted(Counter(m["kind"] for m in mistakes).items())),
        "mistakes_by_detected_by": dict(
            sorted(Counter(m["detected_by"] for m in mistakes).items())
        ),
        "escaped_mistake_rate": rate(escaped, len(changed_sessions)),
        "mistakes_per_100_changed_nodes": rate(len(mistakes), len(changes), 100),
        "self_catch_rate": rate(self_caught, len(mistakes)),
        "repeat_rate": rate(repeats, len(mistakes)),
        "review_coverage": rate(reviewed, len(changed_sessions)),
    }


def guardrail_metrics(data: Data, in_group) -> dict:
    hooks = [h for h in data.hooks if in_group(h["group"])]
    stops = _stops(hooks)
    claude_asks = [s for s in stops if s["group"][1] == "claude" and s["decision"] == "ask"]
    codex_denies = [s for s in stops if s["group"][1] == "codex" and s["decision"] == "deny"]
    codex_used = sum(1 for a in data.approvals if in_group(a["group"]) and a["group"][1] == "codex")
    latency = {}
    for event in sorted({h["event"] for h in hooks}):
        ms = [h["ms"] for h in hooks if h["event"] == event]
        latency[event] = {
            "n": len(ms),
            "p50_ms": round(median(ms), 1),
            "p95_ms": round(percentile(ms, 0.95), 1),
        }
    latency_by_language = {}
    for language in sorted({h.get("language") for h in hooks if h.get("language")}):
        latency_by_language[language] = {}
        for event in ("pre-edit", "post-edit"):
            ms = [h["ms"] for h in hooks if h["event"] == event and h.get("language") == language]
            if ms:
                latency_by_language[language][event] = {
                    "n": len(ms),
                    "p50_ms": round(median(ms), 1),
                    "p95_ms": round(percentile(ms, 0.95), 1),
                }
    per_session = defaultdict(int)
    for s, g in data.sessions.items():
        if in_group(g):
            per_session[s] = 0
    for h in hooks:
        if h["session_id"] in per_session:
            per_session[h["session_id"]] += h["tokens_added"]
    sums = list(per_session.values())
    cards = [c for c in data.cards if in_group(c["group"])]
    tools_by_session = defaultdict(list)
    for t in data.tools:
        tools_by_session[t["session_id"]].append(t)
    used = sum(1 for c in cards if _card_used(c, data.changes_at, tools_by_session))
    return {
        "red_flag_stops": len(stops),
        "stop_approval_rate_claude": rate(
            _approved_asks(claude_asks, data.hooks), len(claude_asks)
        ),
        "stop_approval_rate_codex": rate(codex_used, len(codex_denies)),
        "hook_latency": latency,
        "hook_latency_by_language": latency_by_language,
        "hook_errors": sum(1 for h in hooks if h["error"]),
        "hook_calls": len(hooks),
        "context_added_mean": round(statistics.fmean(sums), 1) if sums else None,
        "context_added_p95": percentile(sums, 0.95),
        "card_use": rate(used, len(cards)),
        # hits over lookups: a card is looked up even when it is then not sent (already in the
        # session, over budget), so dividing by cards sent can exceed 1
        "card_cache_hit_rate": rate(
            sum(h["cache_hits"] for h in hooks),
            sum(h["cache_hits"] + (h["cache_misses"] or 0) for h in hooks),
        ),
    }


def retrieval_metrics(ctx, data: Data) -> dict:
    from esworkflow.brain import read_init_timings
    from esworkflow.embed.bench import read_latest

    conn = ctx.conn
    recall = {}
    for role, bench in sorted(read_latest(ctx).items()):
        if not isinstance(bench, dict):
            continue
        best = {
            "mode": "fts",
            "model": None,
            "value": bench.get("fts", {}).get("recall", {}).get("5"),
        }
        for m in bench.get("models") or []:
            value = (m.get("hybrid") or {}).get("recall", {}).get("5")
            if not m.get("error") and value is not None and (best["value"] or 0) <= value:
                best = {"mode": "hybrid", "model": m.get("key"), "value": value}
        recall[role] = {**best, "date": bench.get("date"), "queries": bench.get("queries")}
    handoffs = conn.execute(
        "SELECT count(*) AS n, sum(rating = 'good') AS good, sum(rating = 'bad') AS bad, "
        "sum(mechanical) AS mech FROM handoffs"
    ).fetchone()
    good, bad = handoffs["good"] or 0, handoffs["bad"] or 0
    notes = conn.execute(
        "SELECT count(*) AS n, sum(status = 'stale') AS stale FROM docs "
        "WHERE coalesce(generated_by, '') != 'es-skeleton'"
    ).fetchone()
    written = set()
    for r in conn.execute(
        "SELECT node_ids FROM docs WHERE generated_by IS NULL OR generated_by = 'es-enrich'"
    ):
        written |= _nodes(r["node_ids"])
    covered = sum(1 for c in data.changes if c["node_id"] in written)
    return {
        "recall_at_5": recall,
        "handoff_success": rate(good, good + bad),
        "handoffs_unrated": handoffs["n"] - good - bad,
        "mechanical_handoff_share": rate(handoffs["mech"] or 0, handoffs["n"]),
        "stale_note_share": rate(notes["stale"] or 0, notes["n"]),
        "note_coverage": rate(covered, len(data.changes)),
        "card_size_full": _card_sizes(ctx),
        "setup_time": read_init_timings(ctx),
    }


def _card_sizes(ctx) -> dict:
    sizes = [
        r[0] for r in ctx.conn.execute("SELECT token_count FROM card_cache WHERE detail = 'full'")
    ]
    return {"n": len(sizes), "median": median(sizes), "p95": percentile(sizes, 0.95)}


# ---- the report --------------------------------------------------------------------------


def build_report(
    ctx, *, weeks: int = 4, provider: str | None = None, now: datetime | None = None
) -> dict:
    now = now or datetime.now(UTC)
    labels = window_weeks(now, weeks)
    data = load(ctx, labels, provider)
    seen = set(data.sessions.values()) | {h["group"] for h in data.hooks}
    seen |= {m["group"] for m in data.mistakes}
    groups = sorted(seen)
    columns = {f"{w} {p}": (lambda g, w=w, p=p: g == (w, p)) for w, p in groups}
    columns[TOTAL] = lambda g: True
    report = {
        "generated_at": now.strftime(TS),
        "weeks": labels,
        "provider": provider,
        "columns": list(columns),
        "agent": {name: agent_metrics(data, f) for name, f in columns.items()},
        "guardrail": {name: guardrail_metrics(data, f) for name, f in columns.items()},
        "retrieval": retrieval_metrics(ctx, data),
    }
    baseline = read_baseline(ctx, provider)
    if baseline:
        report["baseline"] = baseline
        report["change"] = change(flatten(report), baseline["values"])
    return report


def flatten(report: dict) -> dict[str, float | int | None]:
    """The numbers of the total column and the retrieval section, as `section.metric` keys."""
    out: dict[str, float | int | None] = {}

    def add(prefix: str, value) -> None:
        if isinstance(value, dict) and set(value) == {"num", "den", "value"}:
            out[prefix] = value["value"]
        elif isinstance(value, dict):
            for k, v in value.items():
                add(f"{prefix}.{k}", v)
        elif isinstance(value, int | float) and not isinstance(value, bool):
            out[prefix] = value
        elif value is None:
            out[prefix] = None

    add("agent", report["agent"][TOTAL])
    add("guardrail", report["guardrail"][TOTAL])
    add("retrieval", report["retrieval"])
    return out


def change(current: dict, baseline: dict) -> dict:
    out = {}
    for key, value in current.items():
        old = baseline.get(key)
        if isinstance(value, int | float) and isinstance(old, int | float):
            out[key] = round(value - old, 4)
    return out


def _baseline_key(provider: str | None) -> str:
    return f"{BASELINE_KEY}:{provider or 'all'}"


def read_baseline(ctx, provider: str | None) -> dict | None:
    row = ctx.conn.execute(
        "SELECT value FROM meta WHERE key = ?", (_baseline_key(provider),)
    ).fetchone()
    try:
        return json.loads(row[0]) if row else None
    except ValueError:
        return None


def set_baseline(ctx, report: dict) -> dict:
    value = {
        "stored_at": report["generated_at"],
        "weeks": report["weeks"],
        "values": flatten(report),
    }
    with db.transaction(ctx.conn):
        ctx.conn.execute(
            "INSERT INTO meta(key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (_baseline_key(report["provider"]), json.dumps(value)),
        )
    return value


# ---- rendering ---------------------------------------------------------------------------


def fmt_rate(r: dict, percent: bool = True) -> str:
    counts = f"({r['num']}/{r['den']})"
    if r["value"] is None:
        return f"n/a {counts}"
    shown = f"{r['value']:.0%}" if percent else f"{r['value']:.1f}"
    return f"{shown} {counts}"


def fmt(value) -> str:
    if value is None:
        return "n/a"
    if isinstance(value, float):
        return f"{value:.1f}"
    return str(value)


def _table(title: str, head: list[str], rows: list[list[str]]) -> list[str]:
    widths = [max(len(str(r[i])) for r in [head, *rows]) for i in range(len(head))]

    def line(cells):
        return "| " + " | ".join(str(c).ljust(w) for c, w in zip(cells, widths, strict=True)) + " |"

    return [
        f"## {title}",
        "",
        line(head),
        "|" + "|".join("-" * (w + 2) for w in widths) + "|",
        *[line(r) for r in rows],
        "",
    ]


def _with_change(report: dict, key: str, cell: str) -> list[str]:
    if "change" not in report:
        return [cell]
    delta = report["change"].get(key)
    return [cell, "" if delta is None else f"{delta:+g}"]


def render(report: dict) -> str:
    cols = report["columns"]
    has_change = "change" in report
    head = ["metric", *cols, *(["change"] if has_change else [])]
    title = f"# EsWorkflow report: {report['weeks'][0]} to {report['weeks'][-1]}" + (
        f", provider {report['provider']}" if report["provider"] else ""
    )
    lines = [title, "", f"Generated {report['generated_at']}."]
    if has_change:
        lines.append(f"Change against the baseline stored {report['baseline']['stored_at']}.")
    lines.append("")

    def metric_rows(section: str, spec: list[tuple[str, str, object]]) -> list[list[str]]:
        rows = []
        for label, key, how in spec:
            cells = [how(report[section][c]) for c in cols]
            total = cells[-1]
            rows.append([label, *cells[:-1], *_with_change(report, f"{section}.{key}", total)])
        return rows

    def get(path, f=fmt):
        def inner(m):
            value = m
            for part in path.split("."):
                value = value.get(part) if isinstance(value, dict) else None
            return f(value)

        return inner

    agent = report["agent"][TOTAL]
    spec = [
        ("sessions", "sessions", get("sessions")),
        ("sessions that changed code", "sessions_changed_code", get("sessions_changed_code")),
        ("changed nodes", "changed_nodes", get("changed_nodes")),
        ("mistakes", "mistakes", get("mistakes")),
    ]
    spec += [
        (
            f"  kind {k}",
            f"mistakes_by_kind.{k}",
            get(f"mistakes_by_kind.{k}", lambda v: str(v or 0)),
        )
        for k in agent["mistakes_by_kind"]
    ]
    spec += [
        (
            f"  detected by {k}",
            f"mistakes_by_detected_by.{k}",
            get(f"mistakes_by_detected_by.{k}", lambda v: str(v or 0)),
        )
        for k in agent["mistakes_by_detected_by"]
    ]
    spec += [
        ("escaped mistake rate", "escaped_mistake_rate", get("escaped_mistake_rate", fmt_rate)),
        (
            "mistakes per 100 changed nodes",
            "mistakes_per_100_changed_nodes",
            get("mistakes_per_100_changed_nodes", lambda r: fmt_rate(r, percent=False)),
        ),
        ("self-catch rate", "self_catch_rate", get("self_catch_rate", fmt_rate)),
        ("repeat rate", "repeat_rate", get("repeat_rate", fmt_rate)),
        ("review coverage", "review_coverage", get("review_coverage", fmt_rate)),
    ]
    lines += _table("Agent quality", head, metric_rows("agent", spec))

    guard = report["guardrail"][TOTAL]
    spec = [
        ("red-flag stops", "red_flag_stops", get("red_flag_stops")),
        (
            "stop approval rate (claude)",
            "stop_approval_rate_claude",
            get("stop_approval_rate_claude", fmt_rate),
        ),
        (
            "stop approval rate (codex)",
            "stop_approval_rate_codex",
            get("stop_approval_rate_codex", fmt_rate),
        ),
    ]
    for event in guard["hook_latency"]:
        spec.append(
            (
                f"latency {event} p50/p95 ms",
                f"hook_latency.{event}.p95_ms",
                lambda m, e=event: (
                    f"{m['hook_latency'][e]['p50_ms']}/{m['hook_latency'][e]['p95_ms']} "
                    f"(n={m['hook_latency'][e]['n']})"
                    if e in m["hook_latency"]
                    else "n/a"
                ),
            )
        )
    by_language = guard.get("hook_latency_by_language", {})
    for language in by_language:
        for event in by_language[language]:
            spec.append(
                (
                    f"latency {event} {language} p50/p95 ms",
                    f"hook_latency_by_language.{language}.{event}.p95_ms",
                    lambda m, lang=language, e=event: (
                        "{p50_ms}/{p95_ms} (n={n})".format(**m["hook_latency_by_language"][lang][e])
                        if e in m.get("hook_latency_by_language", {}).get(lang, {})
                        else "n/a"
                    ),
                )
            )
    spec += [
        ("hook errors", "hook_errors", lambda m: f"{m['hook_errors']} of {m['hook_calls']}"),
        (
            "context added per session mean/p95",
            "context_added_mean",
            lambda m: f"{fmt(m['context_added_mean'])}/{fmt(m['context_added_p95'])}",
        ),
        ("card use", "card_use", get("card_use", fmt_rate)),
        ("card cache hit rate", "card_cache_hit_rate", get("card_cache_hit_rate", fmt_rate)),
    ]
    lines += _table("Guardrail quality", head, metric_rows("guardrail", spec))

    r = report["retrieval"]
    rows = []
    for role, best in r["recall_at_5"].items():
        where = best["mode"] + (f" {best['model']}" if best["model"] else "")
        value = "n/a" if best["value"] is None else format(best["value"], ".2f")
        rows.append(
            [
                f"Recall@5 ({role})",
                f"{value} ({where}, {best['queries']} queries, {best['date']})",
                *_with_change(report, f"retrieval.recall_at_5.{role}.value", "")[1:],
            ]
        )
    if not r["recall_at_5"]:
        rows.append(["Recall@5", "n/a (no benchmark: es bench embed)", *([""] * has_change)])

    def plain(label, key, text):
        rows.append([label, text, *_with_change(report, f"retrieval.{key}", "")[1:]])

    plain("handoff success", "handoff_success", fmt_rate(r["handoff_success"]))
    plain("unrated handoffs", "handoffs_unrated", str(r["handoffs_unrated"]))
    plain(
        "mechanical handoff share",
        "mechanical_handoff_share",
        fmt_rate(r["mechanical_handoff_share"]),
    )
    plain("stale note share", "stale_note_share", fmt_rate(r["stale_note_share"]))
    plain("note coverage of changed nodes", "note_coverage", fmt_rate(r["note_coverage"]))
    size = r["card_size_full"]
    plain(
        "full card size median/p95 tokens",
        "card_size_full.p95",
        f"{fmt(size['median'])}/{fmt(size['p95'])} (n={size['n']})" if size["n"] else "n/a",
    )
    timings = r["setup_time"]
    if timings:
        parts = [
            f"{k} {fmt(timings.get(k))} s" for k in ("graph", "skeleton", "chunks", "embeddings")
        ]
        plain("setup time (last es init)", "setup_time.graph", ", ".join(parts))
    else:
        plain("setup time (last es init)", "setup_time", "n/a")
    lines += _table(
        "Retrieval and memory", ["metric", "value", *(["change"] if has_change else [])], rows
    )
    return "\n".join(lines).rstrip("\n") + "\n"
