"""`es check`: the last gate, independent of any agent hook. Also installs the git pre-commit
hook that runs `es check --staged`."""

from __future__ import annotations

import os
import shlex
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path

from esworkflow import gitutil, paths
from esworkflow.graph import query
from esworkflow.graph.builder import parse_source
from esworkflow.graph.index import in_scope, module_id, sync_with_git
from esworkflow.guard.rules import check_path

OK, FAIL, WARN, INFO = "ok", "fail", "warn", "info"
HOOK_MARKER = "# Installed by EsWorkflow (es check --install-hook)"


@dataclass
class CheckItem:
    name: str
    status: str  # ok | fail | warn | info
    details: list[str] = field(default_factory=list)
    nodes: list[str] = field(default_factory=list)  # nodes behind a failure
    mistake_kind: str = "other"  # logged for the sessions behind a failure at commit time


@dataclass
class CheckReport:
    items: list[CheckItem]
    files: list[str]
    changed_nodes: list[str]
    strict: bool = False
    logged: list[str] = field(default_factory=list)  # mistakes logged for sessions

    @property
    def failed(self) -> bool:
        return any(i.status == FAIL for i in self.items)

    @property
    def exit_code(self) -> int:
        return 1 if self.failed else 0


def _changed_nodes(ctx, files: list[str], staged: bool) -> tuple[list[str], list[str]]:
    """Node ids that differ between HEAD and the index (staged) or the working tree, and the
    files that cannot be parsed."""
    changed: list[str] = []
    broken: list[str] = []
    for rel_path in files:
        if not in_scope(ctx, rel_path):
            continue
        mod = module_id(ctx, rel_path)
        old_text = gitutil.show_file(ctx.root, "HEAD", rel_path)
        if staged:
            new_text = gitutil.show_file(ctx.root, "", rel_path)  # ':path' is the index
        else:
            disk = ctx.root / rel_path
            new_text = (
                disk.read_text(encoding="utf-8", errors="replace") if disk.is_file() else None
            )
        old = {n.id: n for n in parse_source(old_text, rel_path, mod).nodes} if old_text else {}
        new: dict = {}
        if new_text is not None:
            parsed = parse_source(new_text, rel_path, mod)
            if parsed.error:
                broken.append(f"{rel_path}: {parsed.error}")
                continue
            new = {n.id: n for n in parsed.nodes}
        for node_id, node in new.items():
            if node_id not in old or old[node_id].content_hash != node.content_hash:
                changed.append(node_id)
        changed.extend(node_id for node_id in old if node_id not in new)
    return list(dict.fromkeys(changed)), broken


def run_check(
    ctx,
    target: str | None = None,
    *,
    staged: bool = False,
    strict: bool = False,
    run_tests: bool = True,
    runner=None,
) -> CheckReport:
    items: list[CheckItem] = []

    sync = sync_with_git(ctx)
    fresh = CheckItem("graph freshness", OK if not sync.changed else INFO)
    if sync.changed:
        fresh.details.append(f"re-indexed {sync.files_parsed} file(s) that hooks did not see")
    staged_files = gitutil.staged_files(ctx.root)
    files = staged_files if staged else gitutil.changed_files(ctx.root)

    target_nodes: set[str] | None = None
    if target is not None:
        kind, ids = query.resolve_target(ctx, target)
        if kind == "file":
            files = [f for f in files if f == target]
        else:
            info = query.node(ctx, ids[0])
            files = [f for f in files if info and f == info["path"]]
            target_nodes = set(ids)

    brain_item = CheckItem("brain folder not committed", OK)
    for rel_path in staged_files:
        if rel_path == paths.BRAIN_NAME or rel_path.startswith(paths.BRAIN_NAME + "/"):
            brain_item.status = FAIL
            brain_item.details.append(f"{rel_path} is staged: run git rm --cached -r .es")
    items.append(brain_item)

    rule_item = CheckItem("path rules", OK)
    for rel_path in files:
        hit = check_path(ctx, rel_path)
        if hit is not None:
            rule_item.status = FAIL
            rule_item.details.append(f"{rel_path}: {hit.message}")
            rule_item.nodes += [n["id"] for n in query.nodes_in_file(ctx, rel_path)]
    items.append(rule_item)

    changed, broken = _changed_nodes(ctx, files, staged)
    if target_nodes is not None:
        changed = [n for n in changed if n in target_nodes]
    red_item = CheckItem("red flags", OK)
    flags = query.all_flags(ctx)
    if flags:
        for node_id in changed:
            own = query.effective_flag(ctx, node_id, flags)
            if own and own.level == "red":
                red_item.details.append(f"{node_id} is red: {own.reason}")
                red_item.nodes.append(node_id)
                continue
            neighbours = [*query.callers(ctx, node_id), *query.callees(ctx, node_id)]
            for other in neighbours:
                f = query.effective_flag(ctx, other, flags)
                if f and f.level == "red":
                    red_item.details.append(f"{node_id} touches red-flagged {other}: {f.reason}")
                    red_item.nodes.append(node_id)
                    break
    if red_item.details:
        red_item.status = FAIL if strict else WARN
    items.append(red_item)

    syntax_item = CheckItem("syntax", WARN if broken else OK, broken)
    items.append(syntax_item)
    if run_tests:
        items.append(_test_item(ctx, files, changed, staged, runner))
    items.append(_stale_item(ctx, changed))
    items.append(fresh)
    report = CheckReport(items=items, files=files, changed_nodes=changed, strict=strict)
    if staged and report.failed:
        report.logged = log_for_sessions(ctx, report)
    return report


def log_for_sessions(ctx, report: CheckReport) -> list[str]:
    """A blocking failure at commit time is a mistake of the sessions that touched the same
    nodes in the last 24 hours (`detected_by = 'check'`)."""
    from datetime import UTC, datetime, timedelta

    from esworkflow.memory import mistakes

    since = (datetime.now(UTC) - timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%SZ")
    logged: list[str] = []
    for item in report.items:
        if item.status != FAIL or not item.nodes:
            continue
        nodes = list(dict.fromkeys(item.nodes))
        marks = ",".join("?" * len(nodes))
        rows = ctx.conn.execute(
            f"SELECT sc.session_id, s.provider, group_concat(DISTINCT sc.node_id) AS nodes "
            f"FROM session_changes sc JOIN sessions s ON s.id = sc.session_id "
            f"WHERE sc.created_at >= ? AND sc.node_id IN ({marks}) GROUP BY sc.session_id",
            (since, *nodes),
        ).fetchall()
        what = f"es check --staged failed ({item.name}): {item.details[0]}"[: mistakes.MAX_CHARS]
        for r in rows:
            exists = ctx.conn.execute(
                "SELECT 1 FROM mistakes WHERE session_id = ? AND what = ?", (r["session_id"], what)
            ).fetchone()
            if exists:
                continue
            known = query.current_ids(ctx, r["nodes"].split(","))
            result = mistakes.log_mistake(
                ctx,
                item.mistake_kind,
                what,
                "",
                sorted(known),
                "medium",
                detected_by="check",
                session=r["session_id"],
                provider=r["provider"],
            )
            logged.append(result.id)
    return logged


# ---- pre-commit hook ---------------------------------------------------------------------


@dataclass
class HookInstall:
    installed: bool
    path: Path | None
    message: str
    line: str


def es_executable() -> str:
    found = shutil.which("es")
    if found:
        return str(Path(found).resolve())
    candidate = Path(sys.executable).parent / "es"
    return str(candidate)


def hook_line(executable: str | None = None) -> str:
    exe = shlex.quote(executable or es_executable())
    return f"[ -x {exe} ] && exec {exe} check --staged || exit 0"


def hook_text(line: str) -> str:
    return f"#!/bin/sh\n{HOOK_MARKER}\n{line}\n"


def install_pre_commit(cwd: Path, executable: str | None = None, *, ctx=None) -> HookInstall:
    """Write the pre-commit hook unless one exists. With `ctx` the file is recorded in the
    manifest, so `es purge` can tell whether the developer changed it."""
    line = hook_line(executable)
    hooks_path = gitutil.config_get(cwd, "core.hooksPath")
    if hooks_path:
        return HookInstall(
            False,
            None,
            f"core.hooksPath is set ({hooks_path}): the repository was not changed. "
            "Add this line to your own pre-commit hook:",
            line,
        )
    hook = gitutil.common_dir(cwd) / "hooks" / "pre-commit"
    if hook.exists():
        return HookInstall(
            False,
            hook,
            f"{hook} already exists and was not overwritten. Add this line to it:",
            line,
        )
    hook.parent.mkdir(parents=True, exist_ok=True)
    text = hook_text(line)
    hook.write_text(text, encoding="utf-8")
    os.chmod(hook, 0o755)
    if ctx is not None:
        from esworkflow.adapters import skills

        skills.record(ctx, hook, "pre-commit", "git", text)
    return HookInstall(True, hook, f"installed {hook}", line)


def _test_item(ctx, files, changed, staged: bool, runner=None) -> CheckItem:
    """Run the test rules that apply to the changes. A failing `block` rule fails the check, a
    failing `warn` rule warns. The item names the changed nodes each failing rule covers, so a
    failure at commit time is logged for the sessions that touched them."""
    import subprocess

    from esworkflow.guard import testrules
    from esworkflow.guard.rules import rule_applies

    item = CheckItem("test rules", OK, mistake_kind="broke_invariant")
    trigger = "pre-commit" if staged else "check"
    runs = testrules.run_applicable(
        ctx, files, changed, trigger=trigger, runner=runner or subprocess.run
    )
    rules = {r["id"]: r for r in testrules.applicable(ctx, files, changed)} if runs else {}
    passed_lines: list[str] = []
    for run in runs:  # failures first: the first detail names the mistake at commit time
        line = (
            f"{run.rule_id} ({run.severity}): {run.command} in {run.cwd}: {run.message} "
            f"({run.seconds:.1f} s)"
        )
        if run.passed:
            passed_lines.append(line)
            continue
        item.details.append(line)
        item.details += [f"    {out}" for out in run.output_tail.splitlines()[-5:]]
        if run.severity == "block":
            item.status = FAIL
        elif item.status != FAIL:
            item.status = WARN
        rule = rules.get(run.rule_id)
        for node_id in changed:
            info = query.node(ctx, node_id)
            node_files = [info["path"]] if info and info.get("path") else []
            if rule and rule_applies(
                rule, node_files, [node_id], lambda n: query.ancestors(ctx, n)
            ):
                item.nodes.append(node_id)
    item.details += passed_lines
    return item


def _stale_item(ctx, changed: list[str]) -> CheckItem:
    """A warning for stale notes whose nodes are in the changed set."""
    from esworkflow.vault.stale import detect_stale, stale_notes

    item = CheckItem("stale notes", OK)
    if not changed:
        return item
    detect_stale(ctx, changed)
    wanted = set(changed)
    for note in stale_notes(ctx):
        hit = sorted(wanted & set(note.changed + note.missing))
        if hit:
            item.status = WARN
            item.details.append(
                f"{note.path}: {', '.join(hit)} changed (es mem verify after updating the note)"
            )
    return item
