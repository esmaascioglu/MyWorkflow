"""The `es` command line. A thin layer: parse input, call the library, format output.

Exit codes: 0 success, 1 a failed check, 2 usage errors (including "no brain here").
"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import click

from esworkflow import __version__

EXIT_OK, EXIT_FAILED, EXIT_USAGE = 0, 1, 2


def fail(message: str, code: int = EXIT_USAGE) -> None:
    click.echo(f"es: {message}", err=True)
    sys.exit(code)


def open_brain(cwd: Path | None = None):
    from esworkflow import gitutil, paths
    from esworkflow.brain import NoBrain, open_ctx

    cwd = cwd or Path.cwd()
    try:
        return open_ctx(cwd)
    except gitutil.NotAGitRepo:
        fail("not inside a git repository")
    except NoBrain:
        fail("no brain found for this repository: run `es init` first")
    except paths.UnsupportedRepo as exc:
        fail(str(exc))


def start_embed_servers(ctx, keys: list[str] | None = None) -> None:
    """Start the local embedding servers that are down and have a `start_command`: those of
    `keys`, or of the configured roles."""
    from esworkflow.embed.server import ensure_running

    for line in ensure_running(ctx, keys):
        click.echo(f"es: {line}", err=True)


def repo_target(ctx, target: str) -> str:
    """A target as the library expects it: a node id or a repo-relative file path.

    A path that exists relative to the current directory is made repo-relative. A path that
    matches the end of exactly one indexed file is expanded to it.
    """
    from esworkflow import paths
    from esworkflow.graph import query
    from esworkflow.graph.lang import language_for

    candidate = Path(target)
    if language_for(target) is not None or "/" in target or candidate.exists():
        if candidate.exists():
            try:
                return paths.rel(candidate.resolve(), Path.cwd(), root=ctx.root)
            except paths.OutsideRepo:
                fail(f"{target} is outside the repository")
        if query.nodes_in_file(ctx, target):
            return target
        matches = [p for p in query.file_paths(ctx) if p.endswith("/" + target.lstrip("./"))]
        if len(matches) == 1:
            return matches[0]
    return target


def print_skill_report(report) -> None:
    for path in report.written:
        click.echo(f"wrote {path}")
    for path in report.unchanged:
        click.echo(f"unchanged {path}")
    for path in report.kept:
        click.echo(f"kept {path}: not written by es, so it was not overwritten")


def print_index_report(report, title: str = "index") -> None:
    click.echo(
        f"{title}: {report.files_seen} files seen, {report.files_parsed} parsed, "
        f"{report.cache_hits} from cache; nodes +{report.nodes_added} ~{report.nodes_modified} "
        f"-{report.nodes_deleted}; {report.edges_total} edges "
        f"({report.unresolved_edges} unresolved); {report.collisions} id collisions; "
        f"{report.syntax_errors} syntax errors; {report.duration_ms:.0f} ms"
    )
    for path, error in sorted(report.errors.items()):
        click.echo(f"  syntax error in {path}: {error}")
    for note in getattr(report, "notes", []):
        click.echo(f"  {note}")
    for language, n in sorted(getattr(report, "skipped", {}).items()):
        click.echo(f"  skipped {n} {language} file(s): the parser is not installed")


def print_language_stats(ctx) -> None:
    """One line per language: files, nodes, edges and where call targets point."""
    from esworkflow.graph.index import language_stats

    for language, s in sorted(language_stats(ctx).items()):
        calls = s["internal"] + s["external"] + s["unresolved"]
        shares = (
            ", ".join(
                f"{100 * s[k] / calls:.0f}% {k}" for k in ("internal", "external", "unresolved")
            )
            if calls
            else "no calls"
        )
        click.echo(
            f"  {language}: {s['files']} files, {s['nodes']} nodes, {s['edges']} edges; "
            f"call targets {shares}"
        )


@click.group(name="es")
@click.version_option(__version__, prog_name="es", message="%(version)s")
def cli() -> None:
    """EsWorkflow: a local brain for coding agents.

    Example: es init --scope apps/shop, then es cc
    """


# ---- init, status, index -----------------------------------------------------------------


@cli.command()
@click.option("--scope", "scopes", multiple=True, help="Directory to index (repeatable).")
@click.option("--force", is_flag=True, help="Re-parse every file (clears the parse cache).")
def init(scopes: tuple[str, ...], force: bool) -> None:
    """Create or refresh the brain of this repository.

    Example: es init --scope apps/shop --scope libs/common
    """
    from esworkflow import gitutil, paths
    from esworkflow.brain import init_brain

    if sys.version_info < (3, 11):  # noqa: UP036 - preflight for unusual installs
        fail("Python 3.11 or newer is needed")
    if shutil.which("git") is None:
        fail("git is not installed or not on PATH")
    cwd = Path.cwd()
    try:
        root = gitutil.toplevel(cwd)
    except gitutil.NotAGitRepo:
        fail("not inside a git repository: run es init inside the repository to index")
    for scope in scopes:
        if not (root / scope).is_dir() and scope not in (".", ""):
            fail(f"scope {scope} is not a directory under {root}")
    try:
        result = init_brain(cwd, list(scopes) or None, force=force)
    except paths.UnsupportedRepo as exc:
        fail(str(exc))
    ctx = result.ctx
    for message in result.messages:
        click.echo(message)
    click.echo(f"brain: {ctx.brain}")
    click.echo(
        f"scope: {', '.join(ctx.config.scope)}  source roots: {', '.join(ctx.config.source_roots)}"
    )
    print_index_report(result.index_report, "graph")
    print_language_stats(ctx)
    vr = result.vault_report
    click.echo(
        f"vault: {len(vr.written)} notes written, {len(vr.unchanged)} unchanged, "
        f"{len(vr.kept_edited)} kept (edited), {len(vr.removed)} removed"
    )
    cr = result.chunk_report
    kinds = ", ".join(f"{k} {v}" for k, v in sorted(cr.by_kind.items()))
    click.echo(
        f"chunks: {sum(cr.by_kind.values())} ({kinds}); "
        f"{cr.inserted} new, {cr.updated} updated, {cr.deleted} removed"
    )
    click.echo(
        "time: " + ", ".join(f"{name} {seconds:.2f}s" for name, seconds in result.stages.items())
    )
    from esworkflow import jobs

    queued = jobs.counts(ctx).get("queued", 0)
    if queued:
        click.echo(f"background: {queued} job(s) queued (embeddings); follow them with es status")
    click.echo("next: es status · es impact <file> · es flag <node> red --reason ... · es cc")
    ctx.close()


@cli.command()
@click.option("--json", "as_json", is_flag=True)
def status(as_json: bool) -> None:
    """Counts of the graph, the vault and the guard, and a health block with fixes.

    Example: es status --json
    """
    from esworkflow.overview import status as get_status

    ctx = open_brain()
    from esworkflow.overview import health

    data = get_status(ctx)
    data["health"] = health(ctx, data)
    ctx.close()
    if as_json:
        click.echo(json.dumps(data, indent=2))
        return
    click.echo(f"repository: {data['root']}")
    click.echo(
        f"scope: {', '.join(data['scope'])}  branch: {data['branch']}  "
        f"snapshots: {data['snapshots']}  files: {data['files']}"
    )
    kinds = ", ".join(f"{k} {v}" for k, v in sorted(data["nodes_by_kind"].items()))
    click.echo(f"nodes: {data['nodes']} ({kinds})")
    langs = ", ".join(
        f"{name} {s['files']} files {s['nodes']} nodes" for name, s in data["languages"].items()
    )
    click.echo(f"languages: {langs or 'none'}")
    types = ", ".join(f"{k} {v}" for k, v in sorted(data["edges_by_type"].items()))
    click.echo(f"edges: {data['edges']} ({types})")
    click.echo(
        f"unresolved edges: {data['unresolved_edges']} "
        f"({data['unresolved_calls']} calls)  syntax errors: {data['syntax_errors']}"
    )
    click.echo(
        f"notes: {data['notes']} ({data['notes_skeleton']} skeleton, {data['notes_edited']} edited)"
    )
    chunks = ", ".join(f"{k} {v}" for k, v in sorted(data["chunks"].items())) or "none"
    click.echo(f"chunks: {chunks}")
    click.echo(
        f"flags: {data['flags']}  rules: {data['rules']}  "
        f"hook errors (7 days): {data['hook_errors_7d']}"
    )
    sessions = ", ".join(f"{k} {v}" for k, v in data["sessions_7d"].items()) or "none"
    click.echo(
        f"sessions (7 days): {sessions}  reviews: {data['reviews_submitted']} submitted "
        f"of {data['reviews']}  handoffs: {data['handoffs']}"
    )
    lessons = ", ".join(f"{k} {v}" for k, v in sorted(data["lessons"].items())) or "none"
    click.echo(
        f"memory: {data['notes_memory']} notes, {data['mistakes']} mistakes, lessons: {lessons}"
    )
    rate = data["card_cache_hit_rate_7d"]
    click.echo(
        f"cards (7 days): {data['cards_sent_7d']} sent, {data['card_tokens_7d']} tokens, "
        f"cache hit rate {'-' if rate is None else f'{rate:.0%}'}"
    )
    job_counts = ", ".join(f"{k} {v}" for k, v in sorted(data["jobs"].items())) or "none"
    click.echo(f"jobs: {job_counts}")
    if data["embed_roles"]:
        for role, info in data["embed_roles"].items():
            share = info["embedded_share"]
            click.echo(
                f"embeddings ({role}): model {info['model']} ({info['state']}"
                + (f", dim {info['dim']}" if info["dim"] else "")
                + f"), {0 if share is None else share:.0%} of its chunks embedded"
            )
    else:
        click.echo("embeddings: off (keyword search only; set [embed] code and text to switch on)")
    if data["vectors_available"] is False:
        click.echo(f"vectors: {data['vectors_reason']}")
    by_status = ", ".join(f"{k} {v}" for k, v in sorted(data["notes_by_status"].items()))
    click.echo(
        f"notes written by people or enrichment: {by_status or 'none'}; enriched "
        f"{data['enriched_notes']} ({data['enriched_share']:.0%} of internal nodes, "
        f"enrichment {'on' if data['enrich_enabled'] else 'off'})"
    )
    h = data["health"]
    vectors = {True: "available", False: "unavailable", None: "not used"}[h["vectors_available"]]
    click.echo(
        f"health: schema {h['schema_version']}, vectors {vectors}, {len(h['problems'])} problem(s)"
    )
    for p in h["problems"]:
        click.echo(f"  problem: {p['problem']}")
        click.echo(f"      fix: {p['fix']}")


@cli.command()
@click.option("--rebuild", is_flag=True, help="Clear the parse cache and index everything.")
@click.option(
    "--drop-caches",
    is_flag=True,
    help="With --rebuild: also clear the embedding and enrichment caches.",
)
def index(rebuild: bool, drop_caches: bool) -> None:
    """Catch up with the working tree, then refresh notes and chunks.

    Example: es index --rebuild
    """
    from esworkflow.brain import refresh

    if drop_caches and not rebuild:
        fail("--drop-caches needs --rebuild")
    ctx = open_brain()
    report, vault_report, chunk_report, _ = refresh(ctx, rebuild=rebuild, drop_caches=drop_caches)
    print_index_report(report)
    print_language_stats(ctx)
    ctx.close()
    click.echo(
        f"vault: {len(vault_report.written)} written, "
        f"{len(vault_report.kept_edited)} kept (edited); "
        f"chunks: {chunk_report.inserted} new, {chunk_report.updated} updated, "
        f"{chunk_report.deleted} removed"
    )


# ---- impact, why, history ----------------------------------------------------------------


@cli.command()
@click.argument("target", required=False)
@click.option("--hops", default=2, show_default=True, type=click.IntRange(0, 10))
@click.option("--json", "as_json", is_flag=True)
def impact(target: str | None, hops: int, as_json: bool) -> None:
    """Blast radius of a file, a node, or (no target) the uncommitted changes.

    Example: es impact shop/pricing/rules.py --hops 2
    """
    from dataclasses import asdict

    from esworkflow.graph.impact import impact as compute
    from esworkflow.graph.index import sync_with_git
    from esworkflow.graph.query import UnknownTarget

    ctx = open_brain()
    sync_with_git(ctx)
    try:
        result = compute(ctx, [repo_target(ctx, target)] if target else None, hops=hops)
    except UnknownTarget as exc:
        fail(str(exc))
    ctx.close()
    if as_json:
        click.echo(
            json.dumps(
                {
                    "changed": result.changed,
                    "unresolved_out": result.unresolved_out,
                    "rows": [asdict(r) for r in result.rows],
                },
                indent=2,
            )
        )
        return
    if not result.rows:
        click.echo("no changed nodes" if target is None else "nothing found")
        return
    for r in result.rows:
        flag = f"[{r.flag}]" if r.flag else "[-]"
        where = f"{r.path}:{r.start_line}" if r.path else ""
        deleted = " (deleted)" if r.node_id in result.deleted else ""
        click.echo(f"{flag:9} {r.distance}  {r.direction:7} {r.node_id}{deleted}  {where}")
        if r.flag and r.reason:
            on = f" (on {r.flagged_node})" if r.flagged_node != r.node_id else ""
            click.echo(f"          {r.flag}: {r.reason}{on}")
    if result.unresolved_out:
        click.echo(
            f"note: {result.unresolved_out} call(s) from the changed code could not be "
            "resolved; the picture may be incomplete."
        )


@cli.command()
@click.argument("target")
def why(target: str) -> None:
    """What a node is: kind, place, flag, callers, callees, tests, note.

    Example: es why shop.pricing.rules.apply_pricing_rules
    """
    from esworkflow.graph import query
    from esworkflow.overview import describe

    ctx = open_brain()
    target = repo_target(ctx, target)
    try:
        kind, ids = query.resolve_target(ctx, target)
        infos = [describe(ctx, node_id) for node_id in ids]
    except query.UnknownTarget as exc:
        fail(str(exc))
    ctx.close()
    if kind == "node":
        d = infos[0]
        from esworkflow.cards.card import kind_label

        click.echo(f"{d['id']} ({kind_label(d)})")
        click.echo(f"  where: {d['path']}:{d['start_line']}-{d['end_line']}")
        if d["doc"]:
            click.echo(f"  does: {d['doc']}")
        if d["flag"]:
            on = f" (set on {d['flag_on']})" if d["flag_on"] != d["id"] else ""
            click.echo(f"  flag: {d['flag']}: {d['flag_reason']}{on}")
        for label, key in (("callers", "callers"), ("callees", "callees"), ("tests", "tests")):
            values = d[key]
            click.echo(f"  {label} ({len(values)}): " + (", ".join(values) if values else "-"))
        if d["unresolved_calls"]:
            click.echo(f"  unresolved calls: {', '.join(d['unresolved_calls'])}")
        if d["note"]:
            click.echo(f"  note: {d['note']}")
        return
    click.echo(f"{target}: {len(infos)} nodes")
    for d in infos:
        flag = f" [{d['flag']}]" if d["flag"] else ""
        click.echo(
            f"- {d['id']} ({d['kind']}, line {d['start_line']}){flag}: "
            f"{len(d['callers'])} callers, {len(d['callees'])} callees, "
            f"{len(d['tests'])} tests" + (f" — {d['doc']}" if d["doc"] else "")
        )


@cli.command()
@click.argument("target", required=False)
@click.option("--limit", default=20, show_default=True, type=click.IntRange(1, 10000))
def history(target: str | None, limit: int) -> None:
    """Versions of a node or file, or the last snapshots of the project.

    Example: es history shop/pricing/rules.py --limit 5
    """
    from esworkflow.graph.query import UnknownTarget
    from esworkflow.overview import history as get_history

    ctx = open_brain()
    try:
        data = get_history(ctx, repo_target(ctx, target) if target else None, limit)
    except UnknownTarget as exc:
        fail(str(exc))
    ctx.close()
    if data["kind"] == "project":
        for s in data["snapshots"]:
            commit = (s["commit_sha"] or "-")[:10]
            dirty = "+dirty" if s["dirty"] else ""
            session = f" session {s['session_id']}" if s["session_id"] else ""
            click.echo(
                f"#{s['id']:<5} {s['created_at']}  {s['kind']:11} {commit}{dirty}"
                f"{session}  {s['author'] or ''}"
            )
        return
    for e in data["events"]:
        commit = (e["commit"] or "-")[:10] + ("+dirty" if e["dirty"] else "")
        session = f" session {e['session']}" if e["session"] else ""
        author = (e["author"] or "").split("|")[0]
        click.echo(
            f"#{e['snapshot_id']:<5} {e['date']}  {e['change']:8} {e['node_id']}  "
            f"{commit}{session}  {author}"
        )


# ---- flags and rules ---------------------------------------------------------------------


@cli.command()
@click.argument("node", required=False)
@click.argument("level", required=False, type=click.Choice(["red", "orange", "watch", "none"]))
@click.option("--reason", help="Why the node is flagged (required to set a flag).")
def flag(node: str | None, level: str | None, reason: str | None) -> None:
    """List flags, or set (red, orange, watch) or remove (none) the flag of a node.

    Example: es flag shop.pricing.rules.apply_pricing_rules red --reason "prices customers pay"
    """
    from esworkflow.graph.query import UnknownTarget
    from esworkflow.guard import flags

    ctx = open_brain()
    if node is None:
        rows = flags.list_flags(ctx)
        if not rows:
            click.echo("no flags")
        for r in rows:
            click.echo(f"[{r['level']}] {r['node_id']}: {r['reason']}  ({r['set_at']})")
        return
    if level is None:
        fail("give a level: red, orange, watch, or none to remove the flag")
    if level == "none":
        removed = flags.remove_flag(ctx, node)
        click.echo(f"removed the flag of {node}" if removed else f"{node} had no flag")
        return
    if not reason:
        fail("a flag needs a reason: --reason TEXT")
    try:
        flags.set_flag(ctx, node, level, reason, "cli")
    except UnknownTarget as exc:
        fail(str(exc))
    except flags.FlagError as exc:
        fail(str(exc))
    click.echo(f"[{level}] {node}: {reason}")


@cli.group()
def rule() -> None:
    """Hard rules checked on every edit.

    Example: es rule list
    """


@rule.command("add")
@click.option("--kind", "check_kind", type=click.Choice(["path", "review", "test"]), required=True)
@click.option("--deny", "deny", multiple=True, help="Path rule: glob (repeatable).")
@click.option("--node", "nodes", multiple=True, help="Review or test rule: node id (repeatable).")
@click.option("--command", "command", default=None, help="Test rule: the command to run.")
@click.option("--cwd", default=".", help="Test rule: folder to run it in, from the repo root.")
@click.option("--paths", "path_globs", multiple=True, help="Test rule: glob (repeatable).")
@click.option("--timeout", "timeout", type=float, default=None, help="Test rule: seconds.")
@click.option("--text", required=True, help="The rule in one sentence.")
@click.option("--severity", type=click.Choice(["block", "warn"]), default=None)
def rule_add(
    check_kind: str,
    deny: tuple[str, ...],
    nodes: tuple[str, ...],
    command: str | None,
    cwd: str,
    path_globs: tuple[str, ...],
    timeout: float | None,
    text: str,
    severity: str | None,
) -> None:
    """Add a path rule (--deny GLOB), a review invariant (--node ID) or a test rule
    (--command CMD [--cwd DIR] [--paths GLOB] [--node ID]).

    Example: es rule add --kind test --command "pytest -q tests/pricing" --paths "shop/pricing/**"
    --text "Pricing tests pass"
    """
    import shlex

    from esworkflow.graph import query
    from esworkflow.guard import rules

    ctx = open_brain()
    if check_kind != "test" and (command or path_globs or timeout is not None):
        fail("--command, --paths and --timeout belong to a test rule (--kind test)")
    if check_kind == "path":
        if not deny or nodes:
            fail("a path rule takes --deny GLOB (and no --node)")
        spec = {"deny_write": list(deny)}
    elif check_kind == "test":
        if not command or deny:
            fail("a test rule takes --command CMD (and no --deny)")
        unknown = [n for n in nodes if query.node(ctx, n) is None]
        if unknown:
            fail(f"unknown node ids: {', '.join(unknown)}")
        spec = {
            "command": shlex.split(command),
            "cwd": cwd,
            "paths": list(path_globs),
            "nodes": list(nodes),
        }
        if timeout is not None:
            spec["timeout_seconds"] = timeout
    else:
        if not nodes or deny:
            fail("a review rule takes --node ID (and no --deny)")
        unknown = [n for n in nodes if query.node(ctx, n) is None]
        if unknown:
            fail(f"unknown node ids: {', '.join(unknown)}")
        spec = {"nodes": list(nodes)}
    try:
        rule_id = rules.add_rule(
            ctx, text, check_kind, spec, severity or ("warn" if check_kind == "review" else "block")
        )
    except rules.RuleError as exc:
        fail(str(exc))
    click.echo(f"{rule_id}: {text}")


@rule.command("list")
def rule_list() -> None:
    """Every rule with its kind, severity and spec; built-in rules are marked.

    Example: es rule list
    """
    from esworkflow.guard import rules

    ctx = open_brain()
    for r in rules.list_rules(ctx):
        tags = [r["check_kind"], r["severity"]]
        if r["built_in"]:
            tags.append("built-in")
        if not r["active"]:
            tags.append("inactive")
        click.echo(f"{r['id']}  {r['text']}  [{', '.join(tags)}]  {r['spec']}")


@rule.command("remove")
@click.argument("rule_id")
def rule_remove(rule_id: str) -> None:
    """Remove a rule you added (built-in rules stay).

    Example: es rule remove r-004
    """
    from esworkflow.guard import rules

    ctx = open_brain()
    try:
        rules.remove_rule(ctx, rule_id)
    except rules.RuleError as exc:
        fail(str(exc))
    click.echo(f"removed {rule_id}")


# ---- check -------------------------------------------------------------------------------


@cli.command()
@click.argument("target", required=False)
@click.option("--staged", is_flag=True, help="Check the staged files (pre-commit).")
@click.option("--strict", is_flag=True, help="Red flags fail the check instead of warning.")
@click.option("--json", "as_json", is_flag=True)
@click.option("--install-hook", is_flag=True, help="Install the git pre-commit hook.")
@click.option("--no-tests", is_flag=True, help="Do not run the test rules.")
@click.option("--context", "context", is_flag=True, help="Hook context used by a session.")
@click.option("--session", "session_id", default=None, help="With --context: the session id.")
def check(
    target: str | None,
    staged: bool,
    strict: bool,
    as_json: bool,
    install_hook: bool,
    no_tests: bool,
    context: bool,
    session_id: str | None,
) -> None:
    """Brain folder, path rules, test rules, red flags, syntax and graph freshness of the
    changes. With --context: the hook context added to the newest session (or --session ID).

    Example: es check --staged
    """
    from dataclasses import asdict

    from esworkflow.graph.query import UnknownTarget
    from esworkflow.guard.check import install_pre_commit, run_check

    if session_id and not context:
        fail("--session belongs to --context")
    ctx = open_brain()
    if context:
        from esworkflow.cards import usage

        try:
            report = usage.context_report(ctx, session_id)
        except usage.NoSession as exc:
            fail(str(exc))
        click.echo(json.dumps(report, indent=2) if as_json else usage.render(report))
        return
    if install_hook:
        result = install_pre_commit(ctx.root, ctx=ctx)
        click.echo(result.message)
        if not result.installed:
            click.echo(f"  {result.line}")
        return
    try:
        report = run_check(
            ctx,
            repo_target(ctx, target) if target else None,
            staged=staged,
            strict=strict,
            run_tests=not no_tests,
        )
    except UnknownTarget as exc:
        fail(str(exc))
    ctx.close()
    if as_json:
        click.echo(
            json.dumps(
                {
                    "exit_code": report.exit_code,
                    "files": report.files,
                    "changed_nodes": report.changed_nodes,
                    "items": [asdict(i) for i in report.items],
                },
                indent=2,
            )
        )
    else:
        for item in report.items:
            click.echo(f"[{item.status:4}] {item.name}")
            for detail in item.details:
                click.echo(f"       {detail}")
        for mistake_id in report.logged:
            click.echo(f"logged {mistake_id} for the session that touched these nodes")
        if report.failed:
            click.echo("es check failed", err=True)
    sys.exit(report.exit_code)


# ---- background jobs ---------------------------------------------------------------------


@cli.group()
def jobs() -> None:
    """Background jobs (embeddings, enrichment).

    Example: es jobs list
    """


@jobs.command("run")
@click.option("--kind", "kinds", multiple=True, type=click.Choice(["embed", "enrich", "cards"]))
@click.option("--max-seconds", type=float, default=None)
def jobs_run(kinds: tuple[str, ...], max_seconds: float | None) -> None:
    """Run queued jobs until the queue is empty (one worker per brain).

    Example: es jobs run --kind embed --max-seconds 600
    """
    from esworkflow import jobs as jobs_mod

    ctx = open_brain()
    if jobs_mod.lock_holder(ctx) is None and jobs_mod.has_queued(ctx, ("embed", "cards")):
        start_embed_servers(ctx)
    report = jobs_mod.run_with_lock(ctx, kinds or None, max_seconds=max_seconds)
    if report is None:
        click.echo(f"a worker is already running (pid {jobs_mod.lock_holder(ctx)})")
        return
    click.echo(
        f"jobs: {report.done} done, {report.failed} failed, {report.retried} retried"
        + (" (stopped)" if report.stopped else "")
    )
    for error in report.errors:
        click.echo(f"  {error}")


@jobs.command("list")
@click.option("--limit", default=20, show_default=True, type=click.IntRange(1, 1000))
def jobs_list(limit: int) -> None:
    """The newest jobs, with state, attempts and the last error.

    Example: es jobs list --limit 50
    """
    from esworkflow import jobs as jobs_mod

    ctx = open_brain()
    rows = jobs_mod.list_jobs(ctx, limit)
    if not rows:
        click.echo("no jobs")
    for j in rows:
        error = f"  {j['error']}" if j["error"] else ""
        click.echo(
            f"#{j['id']:<5} {j['kind']:7} {j['state']:8} {j['target']}  "
            f"attempts {j['attempts']}  {j['created_at']}{error}"
        )
    holder = jobs_mod.lock_holder(ctx)
    click.echo(f"worker: {'running, pid ' + str(holder) if holder else 'not running'}")


@jobs.command("stop")
def jobs_stop() -> None:
    """Ask the running worker to stop after its current job.

    Example: es jobs stop
    """
    from esworkflow import jobs as jobs_mod

    ctx = open_brain()
    pid = jobs_mod.stop_worker(ctx)
    click.echo(f"asked worker {pid} to stop" if pid else "no worker is running")


# ---- embeddings and benchmark -----------------------------------------------------------


@cli.group()
def embed() -> None:
    """Embeddings for hybrid search (optional; needs an embedding server).

    Example: es embed use text-local --role text
    """


@embed.command("run")
def embed_run() -> None:
    """Embed every chunk that has no vector for the active model yet.

    Example: es embed run
    """
    from esworkflow.embed.pipeline import embed_pending

    ctx = open_brain()
    start_embed_servers(ctx)

    def progress(done: int, total: int) -> None:
        click.echo(f"\rembedded {done}/{total}", nl=False, err=True)

    report = embed_pending(ctx, progress=progress)
    click.echo("", err=True)
    if report.skipped:
        click.echo(report.skipped)
        return
    click.echo(
        f"model {report.model}: {report.seen} chunks to do, {report.cache_hits} from "
        f"cache, {report.embedded} embedded, {report.failed} failed, {report.removed} "
        f"removed; {report.seconds:.1f}s ({report.per_second:.1f} chunks/s)"
    )
    if report.error:
        fail(f"embedding stopped: {report.error}", EXIT_FAILED)


@embed.command("use")
@click.argument("model_key")
@click.option(
    "--role",
    type=click.Choice(["code", "text", "both"]),
    default="both",
    show_default=True,
    help="Which chunks the model serves.",
)
@click.option("--wait", is_flag=True, help="Embed now instead of in the background.")
def embed_use(model_key: str, role: str, wait: bool) -> None:
    """Switch a role to another model from [embed.models]; the old one serves until the new
    one is ready.

    Example: es embed use code-local --role code --wait
    """
    from esworkflow.embed import store
    from esworkflow.embed.client import EmbedError
    from esworkflow.embed.models import ModelError
    from esworkflow.embed.pipeline import use_model

    ctx = open_brain()
    start_embed_servers(ctx, [model_key])
    try:
        report = use_model(ctx, model_key, role, inline=wait)
    except (ModelError, EmbedError, store.VectorsUnavailable) as exc:
        fail(str(exc))
    if report is None:
        click.echo(f"{model_key} ({role}): building in the background; follow it with es status")
    elif report.ready:
        click.echo(
            f"{model_key} is active: {report.embedded} embedded, {report.cache_hits} from cache"
        )
    else:
        fail(f"{model_key} is not ready: {report.error or 'chunks left'}", EXIT_FAILED)


@cli.group()
def bench() -> None:
    """Benchmarks on your own code.

    Example: es bench embed --models code-local,text-local
    """


@bench.command("init")
def bench_init() -> None:
    """Write a template eval set to .es/evals/retrieval.jsonl.

    Example: es bench init
    """
    from esworkflow.embed.bench import write_template

    ctx = open_brain()
    try:
        path = write_template(ctx)
    except FileExistsError as exc:
        fail(str(exc))
    click.echo(f"wrote {path}")
    click.echo(
        "Replace the five examples with 30 to 50 real questions from your own work, one "
        'JSON object per line: {"query": ..., "relevant": [node ids]}.'
    )


@bench.command("embed")
@click.option("--models", "model_list", required=True, help="Comma-separated model keys.")
@click.option("--set", "set_path", type=click.Path(path_type=Path), default=None)
@click.option("--k", "ks", default="5,10", show_default=True)
@click.option("--keep", is_flag=True, help="Keep the temporary vector tables.")
@click.option(
    "--role",
    type=click.Choice(["code", "text"]),
    default="code",
    show_default=True,
    help="code: search code chunks; text: search notes, claims, episodes, mistakes.",
)
def bench_embed(model_list: str, set_path: Path | None, ks: str, keep: bool, role: str) -> None:
    """Recall@k, MRR, latency and throughput of each model in fts, vec and hybrid modes.

    Example: es bench embed --models code-local,text-local --role code
    """
    from esworkflow.embed import store
    from esworkflow.embed.bench import run_bench, table_lines
    from esworkflow.embed.models import ModelError

    ctx = open_brain()
    start_embed_servers(ctx, [m.strip() for m in model_list.split(",") if m.strip()])
    try:
        k_values = tuple(int(k) for k in ks.split(",") if k.strip())
        result = run_bench(
            ctx,
            [m.strip() for m in model_list.split(",") if m.strip()],
            set_path,
            k_values,
            keep=keep,
            role=role,
        )
    except (ValueError, ModelError, store.VectorsUnavailable, FileNotFoundError) as exc:
        fail(str(exc))
    for line in result.skipped:
        click.echo(f"skipped {line}")
    for line in table_lines(result):
        click.echo(line)
    click.echo(f"report: {result.report_path}")


# ---- enrichment --------------------------------------------------------------------------


@cli.group()
def enrich() -> None:
    """Inferred notes written by a language model (off unless you run or enable it).

    Example: es enrich run --max-nodes 20
    """


@enrich.command("run")
@click.option("--max-nodes", type=click.IntRange(1, 10000), default=None)
@click.option("--node", "node_id", default=None, help="Enrich one node.")
def enrich_run(max_nodes: int | None, node_id: str | None) -> None:
    """Describe important nodes with the configured command (sends their code to it).

    Example: es enrich run --node shop.pricing.rules.apply_pricing_rules
    """
    from esworkflow.enrich.job import run_enrich

    ctx = open_brain()
    report = run_enrich(ctx, max_nodes=max_nodes, node=node_id)
    click.echo(
        f"enrich: {len(report.written)} written, {len(report.unchanged)} unchanged, "
        f"{len(report.cached)} from cache, "
        f"{len(report.kept)} kept (edited by a person), {len(report.failed)} failed; "
        f"{report.calls} model call(s)"
    )
    for failed, reason in report.failed:
        click.echo(f"  failed {failed}: {reason}")
    if report.failed and not report.written and not report.cached:
        sys.exit(EXIT_FAILED)


@enrich.command("status")
def enrich_status_cmd() -> None:
    """Enrichment settings and how many nodes have inferred notes.

    Example: es enrich status
    """
    from esworkflow.enrich.job import enrich_status

    ctx = open_brain()
    data = enrich_status(ctx)
    click.echo(
        f"enrichment {'enabled' if data['enabled'] else 'off'} (command: "
        f"{' '.join(data['command'])}); {data['enriched_notes']} enriched notes for "
        f"{data['internal_nodes']} internal nodes ({data['share']:.0%}); "
        f"{data['cache_entries']} cached answers"
    )


# ---- memory ------------------------------------------------------------------------------


@cli.group(invoke_without_command=True)
@click.option("--json", "as_json", is_flag=True)
@click.pass_context
def handoff(click_ctx: click.Context, as_json: bool) -> None:
    """Print the newest handoff. `es handoff rate good|bad` rates one.

    Example: es handoff --json
    """
    from esworkflow.memory.handoff import handoff_text, latest

    if click_ctx.invoked_subcommand is not None:
        return
    ctx = open_brain()
    h = latest(ctx)
    if h is None:
        click.echo("no handoff yet" if not as_json else "null")
        return
    if as_json:
        click.echo(json.dumps(h.as_dict(), indent=2))
        return
    click.echo(handoff_text(h))


@handoff.command("rate")
@click.argument("rating", type=click.Choice(["good", "bad"]))
@click.option("--id", "handoff_id", type=int, default=None, help="Handoff id (default: newest).")
def handoff_rate(rating: str, handoff_id: int | None) -> None:
    """Rate the handoff you resumed from: did it get you going again?

    Example: es handoff rate good
    """
    from esworkflow.memory import MemoryInputError
    from esworkflow.memory.handoff import rate

    ctx = open_brain()
    try:
        h = rate(ctx, rating, handoff_id)
    except MemoryInputError as exc:
        fail(str(exc))
    click.echo(f"handoff {h.id} ({h.created_at}, {h.goal[:60]}) rated {rating}")


# ---- report ------------------------------------------------------------------------------


@cli.command()
@click.option("--weeks", type=click.IntRange(1, 104), default=4, show_default=True)
@click.option("--provider", type=click.Choice(["claude", "codex"]), default=None)
@click.option("--json", "as_json", is_flag=True)
@click.option("--out", "out", type=click.Path(dir_okay=False, path_type=Path), default=None)
@click.option("--set-baseline", is_flag=True, help="Store these numbers as the baseline.")
def report(
    weeks: int, provider: str | None, as_json: bool, out: Path | None, set_baseline: bool
) -> None:
    """Agent quality, guardrail quality, retrieval and memory, by ISO week and provider.

    Rates show their counts; a rate with nothing to divide by is n/a.

    Example: es report --weeks 4 --out report.md
    """
    from esworkflow.report.report import build_report, render
    from esworkflow.report.report import set_baseline as store_baseline

    ctx = open_brain()
    data = build_report(ctx, weeks=weeks, provider=provider)
    text = render(data)
    if out is not None:
        out.write_text(text, encoding="utf-8")
    if as_json:
        click.echo(json.dumps(data, indent=2))
    elif out is None:
        click.echo(text, nl=False)
    else:
        click.echo(f"wrote {out}")
    if set_baseline:
        stored = store_baseline(ctx, data)
        click.echo(f"baseline stored ({stored['stored_at']})", err=as_json)


# ---- backup ------------------------------------------------------------------------------


@cli.command()
@click.option(
    "--to",
    "to",
    type=click.Path(file_okay=False, path_type=Path),
    default=None,
    help="Folder that holds the backups (default ~/.es-backups/<repo>-<hash>/).",
)
@click.option("--keep", type=click.IntRange(1, 1000), default=5, show_default=True)
@click.option("--list", "list_only", is_flag=True, help="List the backups.")
@click.option(
    "--restore",
    "restore_from",
    type=click.Path(file_okay=False, path_type=Path),
    default=None,
    help="Restore this backup folder into .es/.",
)
@click.option("--force", is_flag=True, help="With --restore: replace an existing .es/.")
def backup(
    to: Path | None, keep: int, list_only: bool, restore_from: Path | None, force: bool
) -> None:
    """Copy the brain (database, config, notes, eval sets) outside the repository.

    Example: es backup --keep 10
    """
    import sqlite3

    from esworkflow import backup as backup_mod

    if restore_from is not None:
        if list_only:
            fail("--restore and --list do not go together")
        try:
            result = backup_mod.restore(Path.cwd(), restore_from, force=force)
        except (backup_mod.BackupError, OSError) as exc:
            fail(str(exc))
        if result.safety_backup:
            click.echo(f"backed up the replaced brain to {result.safety_backup}")
        click.echo(f"restored {restore_from} into {result.brain}")
        click.echo(", ".join(f"{k} {v}" for k, v in result.counts.items()))
        for line in result.messages:
            click.echo(line)
        return
    if force:
        fail("--force belongs to --restore")
    ctx = open_brain()
    root = to.expanduser() if to else backup_mod.default_root(ctx.brain.parent)
    if list_only:
        entries = backup_mod.list_backups(root)
        if not entries:
            click.echo(f"no backups in {root}")
        for e in entries:
            total = sum((e.get("counts") or {}).values())
            click.echo(
                f"{e['path']}  {e.get('created_at', '?')}  {e['size'] / 1024:.0f} KiB  "
                f"schema {e.get('schema_version', '?')}  {total} rows"
            )
        return
    try:
        result = backup_mod.make_backup(ctx, to=root, keep=keep)
    except (backup_mod.BackupError, OSError, sqlite3.Error) as exc:
        fail(str(exc))
    click.echo(f"backup written to {result.path}")
    for path in result.removed:
        click.echo(f"removed old backup {path}")
    if result.first:
        click.echo(backup_mod.NOTICE)


@cli.command()
@click.option("--yes", is_flag=True, help="Do not ask for confirmation.")
@click.option("--skills", "with_skills", is_flag=True, help="Also remove the user-level skills.")
@click.option("--dry-run", is_flag=True, help="Print the plan only.")
def purge(yes: bool, with_skills: bool, dry_run: bool) -> None:
    """Remove EsWorkflow from this repository: the brain, the exclude lines, the Codex files
    and the pre-commit hook es wrote. Files you changed are kept. Backups are not touched.

    Example: es purge --dry-run
    """
    from esworkflow import gitutil
    from esworkflow.purge import make_plan, run_plan

    try:
        plan = make_plan(Path.cwd(), with_skills=with_skills)
    except gitutil.GitError as exc:
        fail(str(exc))
    if not plan.removed:
        click.echo("nothing to remove")
    else:
        click.echo("plan:")
        for step in plan.removed:
            click.echo(f"  {step.line()}")
    for step in plan.kept:
        click.echo(f"  {step.line()}")
    backups_note = "backups under ~/.es-backups/ are not touched"
    if dry_run or not plan.removed:
        click.echo(backups_note)
        return
    if not yes:
        click.confirm("remove these?", abort=True)
    problems = run_plan(plan)
    for problem in problems:
        click.echo(f"could not remove {problem}", err=True)
    click.echo(f"removed {len(plan.removed) - len(problems)} item(s); {backups_note}")
    if problems:
        sys.exit(1)


@cli.group()
def note() -> None:
    """Notes: durable facts about the code.

    Example: es note add "floors come from config" --node shop.pricing.rules.apply_pricing_rules
    """


@note.command("add")
@click.argument("text")
@click.option("--node", "nodes", multiple=True, help="Node id (repeatable).")
def note_add_cmd(text: str, nodes: tuple[str, ...]) -> None:
    """A fact from the developer (kind stated).

    Example: es note add "floors come from config" --node shop.pricing.rules.apply_pricing_rules
    """
    from esworkflow.memory import MemoryInputError
    from esworkflow.memory.notes import add_note

    ctx = open_brain()
    try:
        note_id = add_note(ctx, text, "stated", list(nodes), session=None, source="developer")
    except MemoryInputError as exc:
        fail(str(exc))
    click.echo(f"{note_id}: {text}")


@cli.group()
def mistake() -> None:
    """Mistakes found by people, CI or agents.

    Example: es mistake list
    """


@mistake.command("add")
@click.option(
    "--kind",
    required=True,
    type=click.Choice(
        [
            "missed_caller",
            "broke_invariant",
            "wrong_assumption",
            "skipped_test",
            "scope_creep",
            "other",
        ]
    ),
)
@click.option("--what", required=True)
@click.option("--fix", default="")
@click.option("--node", "nodes", multiple=True, help="Node id (repeatable).")
@click.option("--severity", type=click.Choice(["low", "medium", "high"]), default="medium")
@click.option(
    "--detected-by", "detected_by", type=click.Choice(["user", "reviewer", "ci"]), default="user"
)
@click.option(
    "--provider",
    type=click.Choice(["claude", "codex"]),
    default=None,
    help="The agent that made the mistake, when known.",
)
def mistake_add(kind, what, fix, nodes, severity, detected_by, provider) -> None:
    """Log a mistake that a person or CI found (an escaped mistake).

    Example: es mistake add --kind missed_caller --what "missed a caller" --detected-by reviewer
    """
    from esworkflow.memory import MemoryInputError
    from esworkflow.memory.mistakes import log_mistake

    ctx = open_brain()
    try:
        r = log_mistake(
            ctx,
            kind,
            what,
            fix,
            list(nodes),
            severity,
            detected_by=detected_by,
            session=None,
            provider=provider,
            use_vectors=True,
        )
    except MemoryInputError as exc:
        fail(str(exc))
    click.echo(f"{r.id}: lesson {r.lesson_id} (seen {r.lesson_count}, {r.lesson_status})")


@mistake.command("list")
@click.option("--limit", default=20, show_default=True, type=click.IntRange(1, 1000))
def mistake_list(limit: int) -> None:
    """The newest mistakes, with kind, severity, who found them and their lesson.

    Example: es mistake list --limit 50
    """
    from esworkflow.memory.mistakes import list_mistakes

    ctx = open_brain()
    rows = list_mistakes(ctx, limit)
    if not rows:
        click.echo("no mistakes")
    for m in rows:
        nodes = f" [{', '.join(m.node_ids)}]" if m.node_ids else ""
        click.echo(
            f"{m.id} {m.created_at[:10]} {m.kind} ({m.severity}, by {m.detected_by}, "
            f"{m.provider or '-'}) {m.what}{nodes} lesson {m.lesson_id}"
        )


@cli.group()
def lesson() -> None:
    """Lessons: repeated mistakes; accept one to turn it into a review rule.

    Example: es lesson list
    """


@lesson.command("list")
def lesson_list() -> None:
    """Lessons with their status, kind, count and the rule they became.

    Example: es lesson list
    """
    from esworkflow.memory.lessons import list_lessons

    ctx = open_brain()
    rows = list_lessons(ctx)
    if not rows:
        click.echo("no lessons")
    for les in rows:
        extra = f" -> {les.promoted_to}" if les.promoted_to else ""
        click.echo(f"{les.id} [{les.status}] {les.kind} seen {les.count}: {les.text}{extra}")


@lesson.command("accept")
@click.argument("lesson_id")
@click.option("--as", "as_kind", type=click.Choice(["review", "test"]), default="review")
@click.option("--command", "command", default=None, help="With --as test: the command to run.")
@click.option("--cwd", default=".", help="With --as test: folder to run it in.")
def lesson_accept(lesson_id: str, as_kind: str, command: str | None, cwd: str) -> None:
    """Turn a lesson into a rule: a review invariant, or with --as test a test rule bound to
    the lesson's nodes.

    Example: es lesson accept L-07 --as test --command "pytest -q tests/test_rules.py"
    """
    import shlex

    from esworkflow.memory import MemoryInputError
    from esworkflow.memory.lessons import accept

    if as_kind == "test" and not command:
        fail("--as test needs --command")
    if as_kind == "review" and command:
        fail("--command belongs to --as test")
    ctx = open_brain()
    spec = {"command": shlex.split(command), "cwd": cwd} if as_kind == "test" else None
    try:
        rule_id = accept(ctx, lesson_id, test_spec=spec)
    except MemoryInputError as exc:
        fail(str(exc))
    click.echo(f"accepted {lesson_id}: rule {rule_id}")


@lesson.command("reject")
@click.argument("lesson_id")
def lesson_reject(lesson_id: str) -> None:
    """Reject a proposed lesson; it is not proposed again.

    Example: es lesson reject L-03
    """
    from esworkflow.memory import MemoryInputError
    from esworkflow.memory.lessons import reject

    ctx = open_brain()
    try:
        reject(ctx, lesson_id)
    except MemoryInputError as exc:
        fail(str(exc))
    click.echo(f"rejected {lesson_id}")


@cli.group()
def mem() -> None:
    """Search the shared memory.

    Example: es mem search "segment floor"
    """


@mem.command("sync")
@click.option("--force", is_flag=True, help="Parse every note, not only the changed ones.")
def mem_sync(force: bool) -> None:
    """Read the notes people wrote in the vault into the brain.

    Example: es mem sync --force
    """
    from esworkflow.vault.sync import sync_vault

    ctx = open_brain()
    report = sync_vault(ctx, force=force)
    click.echo(
        f"vault: {report.scanned} notes, {len(report.synced)} synced, {report.unchanged} "
        f"unchanged, {report.claims} claims, {len(report.skipped)} skipped"
    )
    for rel, reason in report.skipped:
        click.echo(f"  skipped {rel}: {reason}")
    for warning in report.warnings:
        click.echo(f"  warning: {warning}")
    for node_id in report.flags_set:
        click.echo(f"  flag set from the vault on {node_id}")
    for node_id in report.flags_removed:
        click.echo(f"  flag removed (the note no longer sets it) on {node_id}")
    for rel in report.removed:
        click.echo(f"  removed {rel} (the file is gone)")


@mem.command("stale")
def mem_stale() -> None:
    """Notes whose code changed since they were written or verified.

    Example: es mem stale
    """
    from esworkflow.vault.stale import detect_stale, possibly_outdated, stale_notes

    ctx = open_brain()
    detect_stale(ctx)
    notes = stale_notes(ctx)
    if not notes:
        click.echo("no stale notes")
    for n in notes:
        parts = []
        if n.changed:
            parts.append("changed: " + ", ".join(n.changed))
        if n.missing:
            parts.append("gone: " + ", ".join(n.missing))
        click.echo(f"{n.path}: {'; '.join(parts)}")
    if notes:
        click.echo(
            "To clear: update the note, then run es mem verify <note path> to store the "
            "current hashes."
        )
    for claim_id, text, cosine in possibly_outdated(ctx):
        click.echo(f"possibly outdated ({cosine}): {claim_id}: {text}")


@mem.command("verify")
@click.argument("note_path")
def mem_verify(note_path: str) -> None:
    """Store the current hashes of a note's anchors in the note (you checked it is right).

    Example: es mem verify 20-Data/floor.md
    """
    from esworkflow.vault.files import vault_dir
    from esworkflow.vault.frontmatter import FrontmatterError
    from esworkflow.vault.stale import verify_note

    ctx = open_brain()
    root = vault_dir(ctx)
    candidate = Path(note_path)
    if candidate.is_absolute() or candidate.exists():
        try:
            rel = candidate.resolve().relative_to(root.resolve()).as_posix()
        except ValueError:
            fail(f"{note_path} is not inside {root}")
    else:
        rel = note_path.removeprefix(".es/vault/")
    if not (root / rel).is_file():
        fail(f"no note {rel} in {root}")
    try:
        hashes = verify_note(ctx, rel)
    except FrontmatterError as exc:
        fail(f"{rel}: {exc}")
    click.echo(f"verified {rel}: {len(hashes)} node hash(es) stored")


@mem.command("search")
@click.argument("text")
@click.option("--limit", default=10, show_default=True, type=click.IntRange(1, 100))
def mem_search(text: str, limit: int) -> None:
    """Search notes, claims, episodes and mistakes (hybrid; keyword only without embeddings).

    Example: es mem search "segment floor" --limit 5
    """
    from esworkflow.search.hybrid import locate

    ctx = open_brain()
    hits = locate(ctx, text, k=limit, kinds=["note", "claim", "episode", "mistake"])
    if not hits:
        click.echo("nothing found")
    for h in hits:
        click.echo(f"[{h.kind}] {h.ref_id}: {h.summary or ''}")


# ---- Claude Code -------------------------------------------------------------------------


@cli.group()
def setup() -> None:
    """Attach the brain to an agent client.

    Example: es setup claude
    """


@setup.command("claude")
def setup_claude_cmd() -> None:
    """Write .es/adapters/claude/settings.json and the standing instructions.

    Example: es setup claude
    """
    from esworkflow.adapters.claude_setup import SetupError, setup_claude

    ctx = open_brain()
    from esworkflow.adapters.skills import install_skills

    try:
        written = setup_claude(ctx)
    except SetupError as exc:
        fail(str(exc))
    for path in written:
        click.echo(f"wrote {path}")
    print_skill_report(install_skills(ctx, "claude"))
    click.echo("start Claude Code with the gates attached: es cc")


@cli.command(
    "cc",
    context_settings={"ignore_unknown_options": True, "allow_interspersed_args": False},
)
@click.argument("args", nargs=-1, type=click.UNPROCESSED)
def cc(args: tuple[str, ...]) -> None:
    """Start Claude Code with the pre-edit and post-edit gates attached.

    Arguments after `cc` are passed to claude.

    Example: es cc --continue
    """
    import os

    from esworkflow.adapters.claude_setup import SetupError, cc_argv, is_set_up, setup_claude

    ctx = open_brain()
    if not is_set_up(ctx):
        try:
            setup_claude(ctx)
        except SetupError as exc:
            fail(str(exc))
    if shutil.which("claude") is None:
        fail("the claude command is not on PATH: install Claude Code first")
    argv = cc_argv(ctx, list(args))
    ctx.close()
    os.execvp(argv[0], argv)


@setup.command("codex")
def setup_codex_cmd() -> None:
    """Write .codex/hooks.json and .codex/config.toml (untracked only) and the Codex skills.

    Example: es setup codex
    """
    from esworkflow.adapters.claude_setup import SetupError
    from esworkflow.adapters.codex_setup import TRUST_NOTE, setup_codex

    ctx = open_brain()
    try:
        result = setup_codex(ctx)
    except SetupError as exc:
        fail(str(exc))
    for path in result.written:
        click.echo(f"wrote {path}")
    for path in result.backups:
        click.echo(f"backup of the previous file: {path}")
    for path, snippet in result.skipped:
        click.echo(
            f"{path} is tracked by git and was not changed. Add this to the user-level "
            f"file in ~/.codex/ instead:\n{snippet}"
        )
    print_skill_report(result.skills)
    click.echo(TRUST_NOTE)


@cli.command(
    "cx",
    context_settings={"ignore_unknown_options": True, "allow_interspersed_args": False},
)
@click.argument("args", nargs=-1, type=click.UNPROCESSED)
def cx(args: tuple[str, ...]) -> None:
    """Start Codex with the brain hooks and MCP server attached.

    Arguments after `cx` are passed to codex.

    Example: es cx resume --last
    """
    import os

    from esworkflow.adapters.claude_setup import SetupError
    from esworkflow.adapters.codex_setup import TRUST_NOTE, cx_argv, has_codex_entry, setup_codex

    ctx = open_brain()
    if not has_codex_entry(ctx):
        try:
            setup_codex(ctx)
        except SetupError as exc:
            fail(str(exc))
        click.echo(TRUST_NOTE, err=True)
    if shutil.which("codex") is None:
        fail("the codex command is not on PATH: install the Codex CLI first")
    argv = cx_argv(list(args))
    ctx.close()
    os.execvp(argv[0], argv)


@cli.command()
@click.argument("target", required=False)
@click.option("--minutes", type=click.IntRange(1, 24 * 60), help="Default: guard.approval_minutes")
@click.option("--list", "show_list", is_flag=True, help="List recent approvals.")
def approve(target: str | None, minutes: int | None, show_list: bool) -> None:
    """Allow one edit of a red-flagged node or file (for clients that cannot ask).

    Example: es approve shop.pricing.rules.apply_pricing_rules --minutes 30
    """
    from esworkflow.graph.query import UnknownTarget
    from esworkflow.guard import approvals

    ctx = open_brain()
    if show_list or target is None:
        rows = approvals.list_approvals(ctx)
        if not rows:
            click.echo("no approvals")
        for a in rows:
            state = (
                "active"
                if a.active
                else (f"used by {a.used_by_session} at {a.used_at}" if a.used_at else "expired")
            )
            click.echo(
                f"#{a.id} {a.target}  granted {a.granted_at}  expires {a.expires_at}  {state}"
            )
        return
    try:
        a = approvals.grant(ctx, repo_target(ctx, target), minutes)
    except UnknownTarget as exc:
        fail(str(exc))
    except ValueError as exc:
        fail(str(exc))
    click.echo(f"approved one edit of {a.target} until {a.expires_at}")


def main() -> None:
    cli()
