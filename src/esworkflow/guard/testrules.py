"""Run the test commands of hard rules of kind `test`.

A test rule's command is text the developer wrote through the CLI (there is no MCP tool for test
rules). It runs with `subprocess.run`, never through a shell, in `<worktree root>/<cwd>`, with a
timeout. Every run writes a `test_runs` row with the last 40 lines of output. Never called from a
hook.
"""

from __future__ import annotations

import shlex
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass

from esworkflow import db
from esworkflow.graph import query
from esworkflow.guard.rules import active_test_rules, rule_applies
from esworkflow.timeutil import utc_now

TAIL_LINES = 40


@dataclass
class RuleRun:
    rule_id: str
    text: str
    severity: str
    command: str  # one string, for display
    cwd: str
    passed: bool
    seconds: float
    message: str  # one line: "passed", "exit code 1", "timed out after 300 s", ...
    output_tail: str


def applicable(ctx, files, nodes) -> list[dict]:
    """The active test rules that apply to these changed files and nodes."""
    return [
        rule
        for rule in active_test_rules(ctx)
        if rule_applies(rule, files, nodes, lambda n: query.ancestors(ctx, n))
    ]


def required_tests(ctx, files, nodes) -> list[dict]:
    """For the review packet: rule id, the command as one string, the working directory."""
    return [
        {
            "rule_id": rule["id"],
            "command": shlex.join(rule["spec"]["command"]),
            "cwd": rule["spec"].get("cwd") or ".",
            "text": rule["text"],
        }
        for rule in applicable(ctx, files, nodes)
    ]


def tail(text: str, lines: int = TAIL_LINES) -> str:
    return "\n".join(text.rstrip("\n").splitlines()[-lines:])


def run_rule(
    ctx,
    rule: dict,
    *,
    trigger: str,
    session_id: str | None = None,
    runner: Callable = subprocess.run,
) -> RuleRun:
    spec = rule["spec"]
    command = list(spec["command"])
    cwd = spec.get("cwd") or "."
    folder = ctx.root / cwd
    timeout = float(spec.get("timeout_seconds") or 300)
    started = time.perf_counter()
    output, passed = "", False
    if not folder.is_dir():
        message = f"working directory {cwd} does not exist"
    else:
        try:
            done = runner(
                command,
                cwd=folder,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                errors="replace",
                timeout=timeout,
            )
            output = done.stdout or ""
            passed = done.returncode == 0
            message = "passed" if passed else f"exit code {done.returncode}"
        except FileNotFoundError:
            message = f"command not found: {command[0]}"
        except PermissionError:
            message = f"command is not executable: {command[0]}"
        except subprocess.TimeoutExpired as exc:
            out = exc.stdout or ""
            output = out.decode("utf-8", "replace") if isinstance(out, bytes) else out
            message = f"timed out after {timeout:g} s"
    seconds = time.perf_counter() - started
    result = RuleRun(
        rule["id"],
        rule["text"],
        rule["severity"],
        shlex.join(command),
        cwd,
        passed,
        seconds,
        message,
        tail(output),
    )
    record(ctx, result, trigger=trigger, session_id=session_id)
    return result


def record(ctx, run: RuleRun, *, trigger: str, session_id: str | None = None) -> None:
    tail_text = run.output_tail if run.passed else f"{run.message}\n{run.output_tail}".strip()
    with db.transaction(ctx.conn):
        ctx.conn.execute(
            "INSERT INTO test_runs(rule_id, session_id, trigger, passed, seconds, output_tail, "
            "created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                run.rule_id,
                session_id,
                trigger,
                1 if run.passed else 0,
                round(run.seconds, 3),
                tail(tail_text),
                utc_now(),
            ),
        )


def run_applicable(ctx, files, nodes, *, trigger: str, runner=subprocess.run) -> list[RuleRun]:
    return [
        run_rule(ctx, rule, trigger=trigger, runner=runner)
        for rule in applicable(ctx, files, nodes)
    ]
