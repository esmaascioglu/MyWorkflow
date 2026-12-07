import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest
from click.testing import CliRunner

from esworkflow.cli import cli
from esworkflow.guard import check
from esworkflow.guard.flags import set_flag
from tests.conftest import git

RULES = "apps/shop/shop/pricing/rules.py"


@pytest.fixture
def run(monkeypatch):
    def _run(cwd, *args):
        monkeypatch.chdir(cwd)
        return CliRunner().invoke(cli, list(args), catch_exceptions=False)

    return _run


def statuses(report):
    return {i.name: i.status for i in report.items}


def test_clean_check_passes(brain):
    report = check.run_check(brain.ctx)
    assert report.exit_code == 0
    assert set(statuses(report).values()) == {"ok"}


def test_staged_brain_folder_fails(brain, run):
    git(brain.repo, "add", "-f", ".es/config.toml")
    result = run(brain.repo, "check", "--staged")
    assert result.exit_code == 1
    assert "[fail] brain folder not committed" in result.output
    assert ".es/config.toml is staged" in result.output


def test_path_rule_on_changed_file(brain):
    from esworkflow.guard.rules import add_rule

    add_rule(brain.ctx, "No migrations", "path", {"deny_write": ["**/migrations/**"]})
    mig = brain.repo / "apps/shop/migrations"
    mig.mkdir()
    (mig / "0001.py").write_text("x = 1\n")
    report = check.run_check(brain.ctx)
    assert statuses(report)["path rules"] == "fail" and report.exit_code == 1


def test_red_flag_warns_unless_strict(brain):
    set_flag(brain.ctx, "shop.api.routes.get_offer", "red", "public offer endpoint", "cli")
    path = brain.repo / RULES
    path.write_text(
        path.read_text().replace(
            "    floor = _segment_floor(segment)", "    floor = _segment_floor(segment) + 0"
        )
    )
    report = check.run_check(brain.ctx)
    assert statuses(report)["red flags"] == "warn" and report.exit_code == 0
    assert report.changed_nodes == ["shop.pricing.rules.apply_pricing_rules"]
    assert statuses(report)["graph freshness"] == "info"
    strict = check.run_check(brain.ctx, strict=True)
    assert statuses(strict)["red flags"] == "fail" and strict.exit_code == 1
    git(brain.repo, "add", RULES)
    staged = check.run_check(brain.ctx, staged=True)
    assert staged.changed_nodes == ["shop.pricing.rules.apply_pricing_rules"]


def test_syntax_error_warns(brain, run):
    (brain.repo / RULES).write_text("def broken(:\n")
    result = run(brain.repo, "check", "--json")
    data = json.loads(result.output)
    assert result.exit_code == 0
    assert {i["name"]: i["status"] for i in data["items"]}["syntax"] == "warn"


def test_check_target(brain):
    path = brain.repo / RULES
    path.write_text(path.read_text().replace("return SEGMENT_FLOORS[segment]", "return 1.0"))
    report = check.run_check(brain.ctx, "shop.utils.clamp")
    assert report.changed_nodes == []
    report = check.run_check(brain.ctx, RULES)
    assert report.changed_nodes == ["shop.pricing.rules._segment_floor"]


def test_install_hook(brain, run):
    result = run(brain.repo, "check", "--install-hook")
    assert result.exit_code == 0 and "installed" in result.output
    hook = brain.repo / ".git/hooks/pre-commit"
    assert stat.S_IMODE(hook.stat().st_mode) == 0o755
    assert "check --staged" in hook.read_text()
    assert git(brain.repo, "status", "--porcelain") == ""


def test_existing_hook_is_not_overwritten(brain, run):
    hook = brain.repo / ".git/hooks/pre-commit"
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text("#!/bin/sh\necho mine\n")
    result = run(brain.repo, "check", "--install-hook")
    assert "already exists" in result.output and "check --staged" in result.output
    assert hook.read_text() == "#!/bin/sh\necho mine\n"


def test_hooks_path_leaves_repo_alone(brain, run):
    git(brain.repo, "config", "core.hooksPath", ".githooks")
    result = run(brain.repo, "check", "--install-hook")
    assert "core.hooksPath is set" in result.output
    assert not (brain.repo / ".githooks").exists()
    assert not (brain.repo / ".git/hooks/pre-commit").exists()


def test_pre_commit_blocks_brain_folder(brain):
    es = str(Path(sys.executable).parent / "es")
    result = check.install_pre_commit(brain.repo, es)
    assert result.installed
    git(brain.repo, "add", "-f", ".es/config.toml")
    env = {**os.environ, "PATH": f"{Path(es).parent}:{os.environ['PATH']}"}
    commit = subprocess.run(
        ["git", "-c", "commit.gpgsign=false", "commit", "-qm", "oops"],
        cwd=brain.repo,
        capture_output=True,
        text=True,
        env=env,
    )
    assert commit.returncode != 0
    assert "brain folder not committed" in commit.stdout + commit.stderr
