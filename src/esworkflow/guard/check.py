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


@dataclass
class CheckReport:
    items: list[CheckItem]
    files: list[str]
    changed_nodes: list[str]
    strict: bool = False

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
    ctx, target: str | None = None, *, staged: bool = False, strict: bool = False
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
                continue
            neighbours = [*query.callers(ctx, node_id), *query.callees(ctx, node_id)]
            for other in neighbours:
                f = query.effective_flag(ctx, other, flags)
                if f and f.level == "red":
                    red_item.details.append(f"{node_id} touches red-flagged {other}: {f.reason}")
                    break
    if red_item.details:
        red_item.status = FAIL if strict else WARN
    items.append(red_item)

    syntax_item = CheckItem("syntax", WARN if broken else OK, broken)
    items.append(syntax_item)
    items.append(fresh)
    return CheckReport(items=items, files=files, changed_nodes=changed, strict=strict)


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


def install_pre_commit(cwd: Path, executable: str | None = None) -> HookInstall:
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
    hook.write_text(f"#!/bin/sh\n{HOOK_MARKER}\n{line}\n", encoding="utf-8")
    os.chmod(hook, 0o755)
    return HookInstall(True, hook, f"installed {hook}", line)
