"""The session review: the agent checks its own change against tests and invariants, and logs
every mistake. `review_start` builds the packet, `review_submit` stores the verdicts."""

from __future__ import annotations

import json
import re
from pathlib import Path, PurePosixPath

from esworkflow import db, jsoncap
from esworkflow.graph import query
from esworkflow.graph.impact import changes_from_git, impact_of_nodes
from esworkflow.graph.index import sync_with_git
from esworkflow.memory import MemoryInputError, episodes, mistakes, session_parts
from esworkflow.timeutil import utc_now
from esworkflow.vault import knowledge

MAX_TESTS = 20
MAX_SIMILAR = 5
VERDICTS = ("holds", "violated", "cannot_tell")
SUBMIT_SHAPE = (
    "items [{node_id, invariant, verdict: " + "|".join(VERDICTS) + ", evidence}], "
    "tests_run [{id, passed: true|false}] (for a required test, id is its rule_id; tests you "
    "did not run go in skipped), "
    "skipped [text] and mistakes [{kind, what, fix, node_ids, severity}], where kind is one of "
    + ", ".join(mistakes.KINDS)
    + " and severity is one of "
    + ", ".join(mistakes.SEVERITIES)
)
INSTRUCTIONS = (
    "Run every required test (a hard rule: its command in its cwd), then the tests. "
    "Judge each invariant as holds, violated or cannot_tell, with one line of "
    "evidence. List everything you skipped and every mistake you made. Then call review_submit "
    "with " + SUBMIT_SHAPE + "."
)
VENV_PYTHONS = (".venv/bin/python", "venv/bin/python")


def session_changes(ctx, session_id: str | None) -> dict[str, str]:
    """node id -> newest change kind recorded by the post-edit gate for the session."""
    if not session_id:
        return {}
    out: dict[str, str] = {}
    for r in ctx.conn.execute(
        "SELECT node_id, change FROM session_changes WHERE session_id = ? ORDER BY rowid",
        (session_id,),
    ):
        out[r["node_id"]] = r["change"]
    return out


def last_change_rowid(ctx, session_id: str) -> int:
    row = ctx.conn.execute(
        "SELECT max(rowid) FROM session_changes WHERE session_id = ?", (session_id,)
    ).fetchone()
    return row[0] or 0


def project_python(ctx, cwd: str) -> str:
    """The Python of the project's own environment, as seen from `cwd` (a repo-relative
    folder): a venv in that folder, then at the worktree root, then in the main worktree (a
    linked worktree shares the untracked venv of the main one). Else plain `python`."""
    folder = PurePosixPath(cwd)
    for candidate in VENV_PYTHONS:
        if (ctx.root / folder / candidate).exists():
            return str(PurePosixPath(candidate))
    up = PurePosixPath(*([".."] * len(folder.parts))) if folder.parts else PurePosixPath(".")
    for candidate in VENV_PYTHONS:
        if (ctx.root / candidate).exists():
            return str(up / candidate)
    if Path(ctx.main_root) != Path(ctx.root):
        for candidate in VENV_PYTHONS:
            if (Path(ctx.main_root) / candidate).exists():
                return str(Path(ctx.main_root) / candidate)
    return "python"


def mentions(text: str, test_id: str) -> bool:
    """True when `text` names exactly `test_id`, not a longer id that starts with it."""
    pattern = r"(?<![\w./:-])" + re.escape(test_id) + r"(?![\w-])(?!\.\w)"
    return re.search(pattern, text) is not None


def pytest_target(ctx, node_id: str, pythons: dict[str, str] | None = None) -> dict | None:
    """{"id": "<repo path>::<Class>::<test>", "cwd": <source root>, "command": ...}.
    `pythons` caches `project_python` per folder for one review."""
    from esworkflow.graph.lang import language_for

    info = query.node(ctx, node_id)
    if info is None:
        return None
    language = language_for(info["path"] or "")
    if language is None or language.name != "python":
        return None  # pytest runs Python tests only; other languages have no runner here
    module = ctx.conn.execute(
        "SELECT nv.node_id FROM node_versions nv JOIN nodes n ON n.id = nv.node_id "
        "WHERE nv.branch = ? AND nv.path = ? AND nv.valid_to IS NULL AND n.kind = 'module'",
        (ctx.branch, info["path"]),
    ).fetchone()
    if module is None or not node_id.startswith(module[0] + "."):
        return None
    parts = node_id[len(module[0]) + 1 :].split(".")
    path = info["path"]
    cwd = "."
    for root in ctx.config.source_roots:
        if root not in (".", "") and path.startswith(root.rstrip("/") + "/"):
            cwd = root
            break
    local = path if cwd == "." else str(PurePosixPath(path).relative_to(cwd))
    selector = "::".join([local, *parts])
    pythons = {} if pythons is None else pythons
    if cwd not in pythons:
        pythons[cwd] = project_python(ctx, cwd)
    run = f"{pythons[cwd]} -m pytest {selector}"
    command = run if cwd == "." else f"cd {cwd} && {run}"
    return {"id": "::".join([path, *parts]), "cwd": cwd, "command": command}


def test_file_target(ctx, node_id: str) -> dict | None:
    """A test of a language without a runner here (TypeScript, JavaScript): its file, with no
    command. The agent runs it with the project's own test runner, if it has one."""
    info = query.node(ctx, node_id)
    if info is None or not info.get("path"):
        return None
    return {"id": info["path"], "cwd": ".", "command": None, "language": info.get("language")}


def review_start(ctx, session) -> dict:
    from esworkflow.vault.sync import sync_vault

    session_id, provider = session_parts(session)
    sync_with_git(ctx)
    sync_vault(ctx)

    changes = session_changes(ctx, session_id)
    for node_id, change in changes_from_git(ctx).items():
        changes.setdefault(node_id, change)
    flags = query.all_flags(ctx)
    changed = []
    for node_id, change in changes.items():
        info = query.node(ctx, node_id)
        flag = query.effective_flag(ctx, node_id, flags) if info else None
        changed.append(
            {
                "node_id": node_id,
                "change": change,
                "path": info["path"] if info else None,
                "flag": flag.level if flag else None,
            }
        )

    live = [c["node_id"] for c in changed if c["change"] != "deleted"]
    result = impact_of_nodes(ctx, live, hops=2)
    changed_ids = set(changes)
    affected = [
        {
            "node_id": r.node_id,
            "distance": r.distance,
            "direction": r.direction,
            "flag": r.flag,
            "reason": r.reason,
        }
        for r in result.rows
        if r.node_id not in changed_ids
    ]

    invariants, seen_rules = [], set()
    for node_id in [*live, *(a["node_id"] for a in affected)]:
        for fact in knowledge.invariants_for(ctx, node_id):
            rule_id = fact.label.split(",")[0].strip()
            if (rule_id, fact.text) in seen_rules:
                continue
            seen_rules.add((rule_id, fact.text))
            item = {"node_id": node_id, "text": fact.text, "rule_id": rule_id}
            if fact.stale:
                item["stale"] = True
            invariants.append(item)

    tests, seen_tests = [], set()
    pythons: dict[str, str] = {}
    target_ids: set[str] = set()  # one entry per test target: a file can hold several tests
    for node_id in [*live, *(a["node_id"] for a in affected)]:
        candidates = query.tests_for(ctx, node_id)
        if query.is_test_function(
            node_id,
            (query.node(ctx, node_id) or {}).get("kind", ""),
            (query.node(ctx, node_id) or {}).get("path"),
        ):
            candidates = [node_id, *candidates]
        for test_id in candidates:
            if test_id in seen_tests or len(tests) >= MAX_TESTS:
                continue
            seen_tests.add(test_id)
            target = pytest_target(ctx, test_id, pythons) or test_file_target(ctx, test_id)
            if target and target["id"] not in target_ids:
                target_ids.add(target["id"])
                tests.append(target)

    similar, seen_mistakes = [], set()
    for node_id in live:
        for m in mistakes.for_node(ctx, node_id, limit=MAX_SIMILAR, use_vectors=True):
            if m.id in seen_mistakes or len(similar) >= MAX_SIMILAR:
                continue
            seen_mistakes.add(m.id)
            similar.append({"id": m.id, "kind": m.kind, "what": m.what})

    with db.transaction(ctx.conn):
        ctx.conn.execute(
            "INSERT INTO reviews(session_id, provider, changed_nodes, affected_nodes, items, "
            "tests_run, skipped, started_at, submitted_at, last_change_rowid) "
            "VALUES (?, ?, ?, ?, '[]', '[]', '[]', ?, NULL, 0) ON CONFLICT(session_id) DO UPDATE "
            "SET changed_nodes = excluded.changed_nodes, affected_nodes = excluded."
            "affected_nodes, items = '[]', tests_run = '[]', skipped = '[]', "
            "started_at = excluded.started_at, submitted_at = NULL, last_change_rowid = 0",
            (
                session_id or "anonymous",
                provider,
                json.dumps(changed),
                json.dumps(affected),
                utc_now(),
            ),
        )
    packet = {
        "session_id": session_id,
        "changed_nodes": changed,
        "affected_nodes": affected,
        "invariants": invariants,
        "required_tests": _required(ctx, changed),
        "tests": tests,
        "similar_mistakes": similar,
        "instructions": INSTRUCTIONS,
    }
    if not changed:
        packet["instructions"] = "No code changed in this session. Nothing to review."
    return jsoncap.cap(packet)


def _required(ctx, changed: list[dict]) -> list[dict]:
    """The test rules that apply to the changed nodes (and their files)."""
    from esworkflow.guard.testrules import required_tests

    files = list(dict.fromkeys(c["path"] for c in changed if c.get("path")))
    return required_tests(ctx, files, [c["node_id"] for c in changed])


def _reviewed_changes(ctx, sid: str) -> list[dict]:
    row = ctx.conn.execute("SELECT changed_nodes FROM reviews WHERE session_id = ?", (sid,))
    found = row.fetchone()
    try:
        changed = json.loads(found[0]) if found else []
    except (TypeError, ValueError):
        changed = []
    if not changed:
        changed = [{"node_id": n, "change": c} for n, c in session_changes(ctx, sid).items()]
    for c in changed:
        if not c.get("path"):
            info = query.node(ctx, c["node_id"])
            c["path"] = info["path"] if info else None
    return changed


def _check_required(ctx, session, sid, tests_run, reported_texts) -> list[str]:
    """Required tests (test rules) the agent did not run are `skipped_test`; a failed one the
    agent did not report as its own mistake is `broke_invariant`. Both `detected_by = 'check'`.
    Every reported result is recorded in `test_runs` (trigger `review`)."""
    from esworkflow.guard.testrules import RuleRun, record

    logged: list[str] = []
    for req in _required(ctx, _reviewed_changes(ctx, sid)):
        entry = next(
            (
                t
                for t in tests_run
                if str(t.get("id") or "") == req["rule_id"]
                or str(t.get("command") or "") == req["command"]
            ),
            None,
        )
        if entry is None:
            new_id = _log_once(
                ctx,
                session,
                kind="skipped_test",
                what=f"Required test {req['rule_id']} was not run: {req['command']} "
                f"(in {req['cwd']})",
                fix="",
                node_ids=[],
                severity="medium",
                detected_by="check",
            )
        else:
            passed = bool(entry["passed"])
            seconds = entry.get("seconds")
            record(
                ctx,
                RuleRun(
                    req["rule_id"],
                    req["text"],
                    "",
                    req["command"],
                    req["cwd"],
                    passed,
                    float(seconds) if isinstance(seconds, int | float) else 0.0,
                    "passed" if passed else "failed (reported by the agent)",
                    "",
                ),
                trigger="review",
                session_id=sid,
            )
            if passed or any(
                mentions(text, req["rule_id"]) or req["command"] in text for text in reported_texts
            ):
                continue
            new_id = _log_once(
                ctx,
                session,
                kind="broke_invariant",
                what=f"Required test {req['rule_id']} failed: {req['command']} ({req['text']})",
                fix="",
                node_ids=[],
                severity="high",
                detected_by="check",
            )
        if new_id:
            logged.append(new_id)
    return logged


def _validate(items, tests_run, skipped, mistake_entries) -> None:
    if not isinstance(items, list) or not all(isinstance(i, dict) for i in items):
        raise MemoryInputError("items must be a list of objects")
    for item in items:
        if item.get("verdict") not in VERDICTS:
            raise MemoryInputError(f"each item needs a verdict: one of {', '.join(VERDICTS)}")
    if not isinstance(tests_run, list) or not all(isinstance(t, dict) for t in tests_run):
        raise MemoryInputError("tests_run must be a list of objects: " + SUBMIT_SHAPE)
    for test in tests_run:
        if not isinstance(test.get("id") or test.get("command"), str):
            raise MemoryInputError("each entry of tests_run needs an id (or command)")
        if not isinstance(test.get("passed"), bool):
            raise MemoryInputError(
                "each entry of tests_run needs passed: true or false; put tests you did not "
                "run in skipped"
            )
    if not isinstance(skipped, list):
        raise MemoryInputError("skipped must be a list of strings")
    if not isinstance(mistake_entries, list) or not all(
        isinstance(m, dict) for m in mistake_entries
    ):
        raise MemoryInputError("mistakes must be a list of objects")
    for m in mistake_entries:
        if m.get("kind") not in mistakes.KINDS:
            raise MemoryInputError(f"each mistake needs a kind: one of {', '.join(mistakes.KINDS)}")
        if m.get("severity") is not None and m.get("severity") not in mistakes.SEVERITIES:
            raise MemoryInputError(f"severity must be one of {', '.join(mistakes.SEVERITIES)}")
        if not str(m.get("what") or "").strip():
            raise MemoryInputError("each mistake needs `what`")


def _log_once(ctx, session, *, kind, what, fix, node_ids, severity, detected_by) -> str | None:
    """Log a mistake unless the same session already logged the same kind and text (a
    second review_submit must not duplicate mistakes)."""
    session_id, _ = session_parts(session)
    what = what.strip()[: mistakes.MAX_CHARS].strip()
    row = ctx.conn.execute(
        "SELECT id FROM mistakes WHERE coalesce(session_id, '') = ? AND kind = ? AND what = ?",
        (session_id or "", kind, what),
    ).fetchone()
    if row is not None:
        return None
    known = query.current_ids(ctx, list(node_ids or []))
    result = mistakes.log_mistake(
        ctx,
        kind,
        what,
        (fix or "")[: mistakes.MAX_CHARS],
        [n for n in node_ids or [] if n in known],
        severity if severity in mistakes.SEVERITIES else "medium",
        detected_by=detected_by,
        session=session,
        use_vectors=True,
    )
    return result.id


def review_submit(ctx, session, items, tests_run, skipped, mistakes_in) -> dict:
    items, tests_run = items or [], tests_run or []
    skipped, mistakes_in = skipped or [], mistakes_in or []
    _validate(items, tests_run, skipped, mistakes_in)
    session_id, provider = session_parts(session)
    sid = session_id or "anonymous"
    logged: list[str] = []

    for m in mistakes_in:
        new_id = _log_once(
            ctx,
            session,
            kind=m["kind"],
            what=str(m["what"]),
            fix=str(m.get("fix") or ""),
            node_ids=list(m.get("node_ids") or []),
            severity=str(m.get("severity") or "medium"),
            detected_by="self",
        )
        if new_id:
            logged.append(new_id)
    reported_nodes = {n for m in mistakes_in for n in (m.get("node_ids") or [])}
    reported_texts = [f"{m.get('what', '')} {m.get('fix', '')}" for m in mistakes_in]

    for item in items:
        if item.get("verdict") != "violated":
            continue
        node_id = str(item.get("node_id") or "")
        if node_id and node_id in reported_nodes:
            continue
        what = (
            f"Violated invariant on {node_id or 'an unnamed node'}: {item.get('invariant', '')}. "
            f"Evidence: {item.get('evidence', '')}"
        )
        new_id = _log_once(
            ctx,
            session,
            kind="broke_invariant",
            what=what,
            fix="",
            node_ids=[node_id] if node_id else [],
            severity="medium",
            detected_by="check",
        )
        if new_id:
            logged.append(new_id)

    logged += _check_required(ctx, session, sid, tests_run, reported_texts)
    required_ids = {r["rule_id"] for r in _required(ctx, _reviewed_changes(ctx, sid))}
    for test in tests_run:
        if test["passed"] or str(test.get("id") or "") in required_ids:
            continue  # required tests were handled above
        test_id = str(test.get("id") or test.get("command"))
        if any(mentions(text, test_id) for text in reported_texts):
            continue
        new_id = _log_once(
            ctx,
            session,
            kind="skipped_test",
            what=f"Test failed and was not fixed: {test_id}",
            fix="",
            node_ids=[],
            severity="medium",
            detected_by="check",
        )
        if new_id:
            logged.append(new_id)

    exists = ctx.conn.execute("SELECT id FROM reviews WHERE session_id = ?", (sid,)).fetchone()
    now = utc_now()
    with db.transaction(ctx.conn):
        if exists is None:
            changed = [{"node_id": n, "change": c} for n, c in session_changes(ctx, sid).items()]
            ctx.conn.execute(
                "INSERT INTO reviews(session_id, provider, changed_nodes, affected_nodes, "
                "started_at) VALUES (?, ?, ?, '[]', ?)",
                (sid, provider, json.dumps(changed), now),
            )
        ctx.conn.execute(
            "UPDATE reviews SET items = ?, tests_run = ?, skipped = ?, submitted_at = ?, "
            "last_change_rowid = ? WHERE session_id = ?",
            (
                json.dumps(items),
                json.dumps(tests_run),
                json.dumps([str(s) for s in skipped]),
                now,
                last_change_rowid(ctx, sid),
                sid,
            ),
        )
        review_id = ctx.conn.execute(
            "SELECT id FROM reviews WHERE session_id = ?", (sid,)
        ).fetchone()[0]

    open_questions = [
        f"{i.get('node_id', '?')}: {i.get('invariant', '')}".strip()
        for i in items
        if i.get("verdict") == "cannot_tell"
    ] + [str(s) for s in skipped]
    if session_id:
        episodes.write_episode(ctx, session_id)
    after_review(ctx, sid)
    return {"review_id": review_id, "mistakes_logged": logged, "open_questions": open_questions}


EMBED_BUDGET_S = 20


def after_review(ctx, session_id: str) -> None:
    """Embed the session's changed code (20 s budget, the rest is queued), mark stale notes,
    queue enrichment for changed nodes without an enriched note, start the background worker.
    Never raises: a review must not fail because of an optional feature. The inline embedding
    makes no retries and no request past the budget (see `embed_pending(time_budget_s=...)`)."""
    try:
        _after_review(ctx, session_id)
    except Exception:  # noqa: BLE001
        pass


def _after_review(ctx, session_id: str) -> None:
    from esworkflow import jobs
    from esworkflow.vault.stale import detect_stale

    changed = list(session_changes(ctx, session_id))
    try:
        detect_stale(ctx, changed or None)
    except Exception:  # noqa: BLE001
        pass
    if ctx.config.embed_roles and changed:
        try:
            from esworkflow.embed.pipeline import embed_pending

            marks = ",".join("?" * len(changed))
            ids = [
                r[0]
                for r in ctx.conn.execute(
                    f"SELECT id FROM chunks WHERE kind = 'code' AND branch = ? "
                    f"AND ref_id IN ({marks})",
                    (ctx.branch, *changed),
                )
            ]
            embed_pending(ctx, chunk_ids=ids, time_budget_s=EMBED_BUDGET_S)
        except Exception:  # noqa: BLE001
            pass
        jobs.enqueue(ctx, "embed", "all")
        jobs.enqueue(ctx, "cards", "all")
    if ctx.config.enrich_enabled:
        for node_id in changed:
            enriched = ctx.conn.execute(
                "SELECT 1 FROM docs d, json_each(d.node_ids) j WHERE j.value = ? "
                "AND d.generated_by = 'es-enrich'",
                (node_id,),
            ).fetchone()
            if enriched is None and query.node(ctx, node_id) is not None:
                jobs.enqueue(ctx, "enrich", node_id)
    jobs.start_background(ctx)


def review_covers_changes(ctx, session_id: str) -> bool:
    """True when the session's review was submitted after its newest change."""
    row = ctx.conn.execute(
        "SELECT submitted_at, last_change_rowid FROM reviews WHERE session_id = ?",
        (session_id,),
    ).fetchone()
    if row is None or row["submitted_at"] is None:
        return False
    return row["last_change_rowid"] >= last_change_rowid(ctx, session_id)
