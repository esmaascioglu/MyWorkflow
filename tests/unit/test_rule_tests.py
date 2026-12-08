"""Hard rules of kind `test` (sprint 4 step 2)."""

import json
import sys

import pytest
from click.testing import CliRunner

from esworkflow import sessions
from esworkflow.cli import cli
from esworkflow.guard import check, gates, rules, testrules
from esworkflow.memory import lessons
from esworkflow.memory import mistakes as mistakes_mod
from esworkflow.review import review
from esworkflow.vault import knowledge
from tests.conftest import git

APR = "shop.pricing.rules.apply_pricing_rules"
RULES = "apps/shop/shop/pricing/rules.py"
PY = sys.executable
PASS = [PY, "-c", "print('all good')"]
FAIL = [PY, "-c", "import sys; print('boom'); sys.exit(1)"]


def add_test_rule(ctx, command, severity="block", **spec):
    return rules.add_rule(ctx, "pricing tests pass", "test", {"command": command, **spec}, severity)


def edit_rules(brain):
    path = brain.repo / RULES
    path.write_text(
        path.read_text().replace(
            "price = region_adj(price, region)", "price = region_adj(price, region) * 1"
        )
    )
    return path


def one_mistake(brain, mistake_id):
    return mistakes_mod.get(brain.ctx, [mistake_id])[0]


def statuses(report):
    return {i.name: i for i in report.items}


def runs(brain):
    return [
        dict(r)
        for r in brain.ctx.conn.execute(
            "SELECT rule_id, session_id, trigger, passed, output_tail FROM test_runs ORDER BY id"
        )
    ]


# ---- spec and matching -------------------------------------------------------------------


@pytest.mark.parametrize(
    "spec, message",
    [
        ({}, "needs a command"),
        ({"command": "pytest -q"}, "needs a command"),
        ({"command": ["pytest"], "cwd": "../other"}, "inside the repository"),
        ({"command": ["pytest"], "cwd": "/abs"}, "inside the repository"),
        ({"command": ["pytest"], "paths": "a/**"}, "paths of a test rule"),
        ({"command": ["pytest"], "timeout_seconds": 0}, "positive number"),
    ],
)
def test_spec_rejections(spec, message):
    with pytest.raises(rules.RuleError) as err:
        rules.validate_test_spec(spec)
    assert message in str(err.value)


def test_spec_defaults():
    assert rules.validate_test_spec({"command": ["pytest"]}) == {
        "command": ["pytest"],
        "cwd": ".",
        "paths": [],
        "nodes": [],
        "timeout_seconds": 300,
    }


def test_rule_matching_by_path_node_and_containment():
    by_path = {"spec": {"paths": ["apps/shop/shop/pricing/**"], "nodes": []}}
    by_node = {"spec": {"paths": [], "nodes": ["shop.pricing.rules.Pricer"]}}
    everything = {"spec": {"paths": [], "nodes": []}}
    ancestors = {"shop.pricing.rules.Pricer.apply": ["shop.pricing.rules.Pricer"]}

    def up(n):
        return ancestors.get(n, [])

    assert rules.rule_applies(by_path, [RULES], [], up)
    assert not rules.rule_applies(by_path, ["apps/shop/shop/utils.py"], [], up)
    assert rules.rule_applies(by_node, [], ["shop.pricing.rules.Pricer"], up)
    assert rules.rule_applies(by_node, [], ["shop.pricing.rules.Pricer.apply"], up)
    assert not rules.rule_applies(by_node, [], ["shop.utils.clamp"], up)
    assert rules.rule_applies(everything, ["any.py"], [], up)
    assert not rules.rule_applies(everything, [], [], up)


# ---- running -----------------------------------------------------------------------------


def test_run_pass_and_fail_write_test_runs(brain):
    ok = add_test_rule(brain.ctx, PASS)
    bad = add_test_rule(brain.ctx, FAIL)
    by_id = {r["id"]: r for r in rules.active_test_rules(brain.ctx)}
    passed = testrules.run_rule(brain.ctx, by_id[ok], trigger="check")
    failed = testrules.run_rule(brain.ctx, by_id[bad], trigger="check", session_id="s1")
    assert passed.passed and passed.message == "passed"
    assert not failed.passed and failed.message == "exit code 1"
    assert failed.output_tail == "boom"
    rows = runs(brain)
    assert rows[0] == {
        "rule_id": ok,
        "session_id": None,
        "trigger": "check",
        "passed": 1,
        "output_tail": "all good",
    }
    assert rows[1]["passed"] == 0 and rows[1]["output_tail"] == "exit code 1\nboom"


def test_output_tail_keeps_the_last_40_lines(brain):
    rule_id = add_test_rule(brain.ctx, [PY, "-c", "for i in range(100): print(i)"])
    rule = rules.active_test_rules(brain.ctx)[0]
    assert rule["id"] == rule_id
    result = testrules.run_rule(brain.ctx, rule, trigger="check")
    assert result.output_tail.splitlines() == [str(i) for i in range(60, 100)]


def test_timeout_and_missing_command_fail_with_a_message(brain):
    add_test_rule(brain.ctx, [PY, "-c", "import time; time.sleep(10)"], timeout_seconds=0.5)
    add_test_rule(brain.ctx, ["es-no-such-command-xyz", "-q"])
    add_test_rule(brain.ctx, PASS, cwd="no/such/folder")
    slow, missing, nowhere = rules.active_test_rules(brain.ctx)
    timed_out = testrules.run_rule(brain.ctx, slow, trigger="check")
    assert not timed_out.passed and timed_out.message == "timed out after 0.5 s"
    assert timed_out.seconds < 5
    absent = testrules.run_rule(brain.ctx, missing, trigger="check")
    assert not absent.passed and absent.message == "command not found: es-no-such-command-xyz"
    folder = testrules.run_rule(brain.ctx, nowhere, trigger="check")
    assert not folder.passed and "does not exist" in folder.message
    assert [r["passed"] for r in runs(brain)] == [0, 0, 0]


def test_command_runs_in_cwd_without_a_shell(brain):
    add_test_rule(
        brain.ctx, [PY, "-c", "import os; print(os.getcwd())", "; echo injected"], cwd="apps/shop"
    )
    result = testrules.run_rule(brain.ctx, rules.active_test_rules(brain.ctx)[0], trigger="check")
    assert result.passed
    assert result.output_tail.endswith("apps/shop")
    assert "injected" not in result.output_tail


# ---- es check ----------------------------------------------------------------------------


def test_check_runs_applicable_rules(brain):
    add_test_rule(brain.ctx, FAIL, paths=["apps/shop/shop/pricing/**"])
    add_test_rule(brain.ctx, FAIL, severity="warn", paths=["apps/shop/shop/api/**"])
    assert statuses(check.run_check(brain.ctx))["test rules"].status == "ok"  # nothing changed
    assert runs(brain) == []
    edit_rules(brain)
    report = check.run_check(brain.ctx)
    item = statuses(report)["test rules"]
    assert item.status == "fail" and report.exit_code == 1
    assert item.details[0].startswith("r-002 (block): ")
    assert item.nodes == [APR]
    assert [(r["rule_id"], r["trigger"]) for r in runs(brain)] == [("r-002", "check")]
    skipped = check.run_check(brain.ctx, run_tests=False)
    assert "test rules" not in statuses(skipped) and len(runs(brain)) == 1


def test_failing_warn_rule_only_warns(brain):
    add_test_rule(brain.ctx, FAIL, severity="warn", nodes=[APR])
    edit_rules(brain)
    report = check.run_check(brain.ctx)
    assert statuses(report)["test rules"].status == "warn" and report.exit_code == 0


def test_pre_commit_failure_logs_broke_invariant_for_the_session(brain):
    s = sessions.touch(brain.ctx, "commit-1", "claude")
    path = edit_rules(brain)
    gates.post_edit(brain.ctx, gates.EditRequest(s.id, "claude", brain.repo, str(path), None, True))
    add_test_rule(brain.ctx, FAIL, paths=["apps/shop/shop/pricing/**"])
    git(brain.repo, "add", RULES)
    report = check.run_check(brain.ctx, staged=True)
    assert report.exit_code == 1 and len(report.logged) == 1
    m = one_mistake(brain, report.logged[0])
    assert m.kind == "broke_invariant" and m.detected_by == "check"
    assert m.session_id == "commit-1" and APR in m.node_ids
    assert "r-002" in m.what
    assert runs(brain)[0]["trigger"] == "pre-commit"


def test_cli_check_no_tests(brain, monkeypatch):
    add_test_rule(brain.ctx, FAIL)
    edit_rules(brain)
    monkeypatch.chdir(brain.repo)
    failed = CliRunner().invoke(cli, ["check"], catch_exceptions=False)
    assert failed.exit_code == 1 and "[fail] test rules" in failed.output
    skipped = CliRunner().invoke(cli, ["check", "--no-tests"], catch_exceptions=False)
    assert skipped.exit_code == 0 and "test rules" not in skipped.output


# ---- review ------------------------------------------------------------------------------


@pytest.fixture
def changed(brain):
    s = sessions.touch(brain.ctx, "rev-t", "claude")
    path = edit_rules(brain)
    gates.post_edit(brain.ctx, gates.EditRequest(s.id, "claude", brain.repo, str(path), None, True))
    return s


def test_packet_lists_required_tests(brain, changed):
    add_test_rule(brain.ctx, ["pytest", "-q", "tests/pricing"], cwd="apps/shop", nodes=[APR])
    add_test_rule(brain.ctx, PASS, paths=["apps/shop/shop/api/**"])  # does not apply
    packet = review.review_start(brain.ctx, changed)
    assert packet["required_tests"] == [
        {
            "rule_id": "r-002",
            "command": "pytest -q tests/pricing",
            "cwd": "apps/shop",
            "text": "pricing tests pass",
        }
    ]
    assert "required test" in packet["instructions"]


def test_submit_without_required_test_logs_skipped_test(brain, changed):
    add_test_rule(brain.ctx, PASS, nodes=[APR])
    review.review_start(brain.ctx, changed)
    result = review.review_submit(brain.ctx, changed, [], [], [], [])
    assert len(result["mistakes_logged"]) == 1
    m = one_mistake(brain, result["mistakes_logged"][0])
    assert m.kind == "skipped_test" and m.detected_by == "check" and "r-002" in m.what
    again = review.review_submit(brain.ctx, changed, [], [], [], [])
    assert again["mistakes_logged"] == []


def test_submit_with_failed_required_test(brain, changed):
    add_test_rule(brain.ctx, PASS, nodes=[APR])
    review.review_start(brain.ctx, changed)
    result = review.review_submit(
        brain.ctx, changed, [], [{"id": "r-002", "passed": False}], [], []
    )
    assert len(result["mistakes_logged"]) == 1
    m = one_mistake(brain, result["mistakes_logged"][0])
    assert m.kind == "broke_invariant" and m.detected_by == "check"
    assert runs(brain)[-1]["trigger"] == "review" and runs(brain)[-1]["passed"] == 0


def test_submit_with_failed_required_test_reported_by_the_agent(brain, changed):
    add_test_rule(brain.ctx, PASS, nodes=[APR])
    review.review_start(brain.ctx, changed)
    own = {"kind": "broke_invariant", "what": "r-002 fails after my change", "node_ids": [APR]}
    result = review.review_submit(
        brain.ctx, changed, [], [{"id": "r-002", "passed": False}], [], [own]
    )
    kinds = [one_mistake(brain, m).detected_by for m in result["mistakes_logged"]]
    assert kinds == ["self"]


def test_submit_with_passed_required_test_logs_nothing(brain, changed):
    add_test_rule(brain.ctx, PASS, nodes=[APR])
    review.review_start(brain.ctx, changed)
    result = review.review_submit(brain.ctx, changed, [], [{"id": "r-002", "passed": True}], [], [])
    assert result["mistakes_logged"] == []
    assert runs(brain) == [
        {
            "rule_id": "r-002",
            "session_id": "rev-t",
            "trigger": "review",
            "passed": 1,
            "output_tail": "",
        }
    ]


# ---- cards, CLI, lessons -----------------------------------------------------------------


def test_card_invariants_show_bound_test_rules(brain):
    add_test_rule(brain.ctx, PASS, nodes=[APR])
    add_test_rule(brain.ctx, PASS)  # applies to every change: not on every card
    facts = knowledge.invariants_for(brain.ctx, APR)
    assert [f.render() for f in facts] == ["pricing tests pass (r-002, test, block)"]
    other = knowledge.invariants_for(brain.ctx, "shop.utils.clamp")
    assert other == []


def test_cli_rule_add_test(brain, monkeypatch):
    monkeypatch.chdir(brain.repo)
    result = CliRunner().invoke(
        cli,
        [
            "rule",
            "add",
            "--kind",
            "test",
            "--command",
            "pytest -q 'tests/pricing dir'",
            "--cwd",
            "apps/shop",
            "--paths",
            "apps/shop/shop/pricing/**",
            "--text",
            "pricing tests pass",
        ],
        catch_exceptions=False,
    )
    assert result.exit_code == 0, result.output
    row = brain.ctx.conn.execute("SELECT spec, severity FROM rules WHERE id = 'r-002'").fetchone()
    assert json.loads(row["spec"])["command"] == ["pytest", "-q", "tests/pricing dir"]
    assert row["severity"] == "block"
    wrong = CliRunner().invoke(
        cli, ["rule", "add", "--kind", "path", "--deny", "x", "--command", "y", "--text", "t"]
    )
    assert wrong.exit_code != 0 and "belong to a test rule" in wrong.output


def test_lesson_accept_as_test(brain, monkeypatch):
    s = sessions.touch(brain.ctx, "les", "claude")
    for i in range(3):
        mistakes_mod.log_mistake(
            brain.ctx,
            "missed_caller",
            f"forgot caller {i}.",
            "",
            [APR],
            detected_by="self",
            session=s,
        )
    assert lessons.get(brain.ctx, "L-01").status == "proposed"
    monkeypatch.chdir(brain.repo)
    result = CliRunner().invoke(
        cli,
        [
            "lesson",
            "accept",
            "L-01",
            "--as",
            "test",
            "--command",
            "pytest -q",
            "--cwd",
            "apps/shop",
        ],
        catch_exceptions=False,
    )
    assert result.exit_code == 0, result.output
    rule = [r for r in rules.list_rules(brain.ctx) if r["check_kind"] == "test"][0]
    spec = json.loads(rule["spec"])
    assert spec["command"] == ["pytest", "-q"] and spec["cwd"] == "apps/shop"
    assert spec["nodes"] == [APR] and rule["severity"] == "block"
    assert lessons.get(brain.ctx, "L-01").promoted_to == rule["id"]
