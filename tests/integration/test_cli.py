import json

import pytest
from click.testing import CliRunner

from esworkflow.cli import cli
from tests.conftest import git


@pytest.fixture
def run(monkeypatch):
    def _run(cwd, *args):
        monkeypatch.chdir(cwd)
        return CliRunner().invoke(cli, list(args), catch_exceptions=False)

    return _run


@pytest.fixture
def repo(sample_repo, run):
    result = run(sample_repo, "init", "--scope", "apps/shop")
    assert result.exit_code == 0, result.output
    return sample_repo


def test_init_twice_and_clean_status(sample_repo, run):
    first = run(sample_repo, "init", "--scope", "apps/shop")
    assert first.exit_code == 0, first.output
    assert "13 parsed" in first.output and "time: graph" in first.output
    second = run(sample_repo, "init")
    assert second.exit_code == 0
    assert "0 parsed" in second.output
    assert "scope: apps/shop" in second.output
    assert git(sample_repo, "status", "--porcelain") == ""
    assert ".es/" in (sample_repo / ".git/info/exclude").read_text()
    assert not (sample_repo / ".gitignore").exists()


def test_init_outside_git_repo(tmp_path, run):
    result = run(tmp_path, "init")
    assert result.exit_code == 2
    assert "not inside a git repository" in result.output


def test_commands_without_brain(sample_repo, run):
    result = run(sample_repo, "status")
    assert result.exit_code == 2
    assert "run `es init` first" in result.output


def test_status(repo, run):
    result = run(repo, "status")
    assert result.exit_code == 0
    assert "nodes:" in result.output and "edges:" in result.output and "notes:" in result.output
    data = json.loads(run(repo, "status", "--json").output)
    graph = json.loads((repo / ".es/vault/_graph/graph.json").read_text())
    assert data["nodes"] == len(graph["nodes"])
    assert data["edges"] == len(graph["edges"])
    assert data["notes"] > 0 and data["rules"] == 2


def test_index(repo, run):
    result = run(repo, "index")
    assert result.exit_code == 0 and "0 parsed" in result.output
    rebuilt = run(repo, "index", "--rebuild")
    assert rebuilt.exit_code == 0 and "13 parsed" in rebuilt.output


def test_impact(repo, run):
    result = run(repo, "impact", "apps/shop/shop/pricing/rules.py")
    assert result.exit_code == 0
    assert "shop.api.routes.get_offer" in result.output
    # a path relative to the current folder, and a path suffix
    assert "get_offer" in run(repo / "apps/shop", "impact", "shop/pricing/rules.py").output
    data = json.loads(run(repo, "impact", "shop.utils.clamp", "--hops", "1", "--json").output)
    assert data["changed"] == ["shop.utils.clamp"]
    assert run(repo, "impact").output.strip() == "no changed nodes"
    bad = run(repo, "impact", "shop.utils.clam")
    assert bad.exit_code == 2 and "shop.utils.clamp" in bad.output


def test_why(repo, run):
    result = run(repo, "why", "shop.pricing.rules.apply_pricing_rules")
    assert result.exit_code == 0
    assert "callers (2)" in result.output
    assert "tests.pricing.test_rules.test_floor" in result.output
    assert "note:" in result.output
    file_result = run(repo, "why", "apps/shop/shop/api/routes.py")
    assert "shop.api.routes.health" in file_result.output


def test_history(repo, run):
    path = repo / "apps/shop/shop/utils.py"
    path.write_text(
        path.read_text().replace("max(low, min(value, high))", "min(max(value, low), high)")
    )
    run(repo, "index")
    result = run(repo, "history", "shop.utils.clamp")
    assert result.exit_code == 0
    lines = result.output.strip().splitlines()
    assert "modified" in lines[0] and "added" in lines[-1]
    assert "full" in run(repo, "history").output
    assert "shop.utils.load_plugin" in run(repo, "history", "apps/shop/shop/utils.py").output


def test_flag(repo, run):
    assert run(repo, "flag").output.strip() == "no flags"
    missing = run(repo, "flag", "shop.api.routes.get_offer", "red")
    assert missing.exit_code == 2 and "reason" in missing.output
    ok = run(repo, "flag", "shop.api.routes.get_offer", "red", "--reason", "public offer endpoint")
    assert ok.exit_code == 0
    assert "[red] shop.api.routes.get_offer: public offer endpoint" in run(repo, "flag").output
    assert run(repo, "flag", "shop.nope", "red", "--reason", "x").exit_code == 2
    assert "removed" in run(repo, "flag", "shop.api.routes.get_offer", "none").output


def test_rules(repo, run):
    added = run(
        repo,
        "rule",
        "add",
        "--kind",
        "path",
        "--deny",
        "**/migrations/**",
        "--text",
        "No migrations",
    )
    assert added.exit_code == 0 and added.output.startswith("r-002")
    listed = run(repo, "rule", "list").output
    assert "r-000" in listed and "built-in" in listed and "r-002" in listed
    assert run(repo, "rule", "remove", "r-000").exit_code == 2
    assert run(repo, "rule", "remove", "r-002").exit_code == 0


def test_sprint4_commands_exist():
    assert {"report", "backup", "purge"} <= set(cli.commands)


def test_every_command_help_has_an_example():
    import click

    def walk(cmd, path):
        yield " ".join(path), cmd
        if isinstance(cmd, click.Group):
            for name, sub in cmd.commands.items():
                yield from walk(sub, [*path, name])

    missing = [path for path, cmd in walk(cli, ["es"]) if "Example: es" not in (cmd.help or "")]
    assert missing == []
