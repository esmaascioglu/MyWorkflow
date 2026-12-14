"""`es init` and the index across languages: config writing, re-runs, deletions and the walk.

Regression tests for the review of sprint 5 steps 3 to 6.
"""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

from esworkflow.graph.lang import REGISTRY

BRAINS = Path(__file__).parent.parent / "fixtures" / "brains"
needs_extra = pytest.mark.skipif(
    not REGISTRY["typescript"].available(), reason="needs the typescript extra"
)


def _config(repo: Path) -> str:
    return (repo / ".es" / "config.toml").read_text(encoding="utf-8")


def test_new_config_keeps_the_optional_sections(sample_repo):
    from esworkflow.brain import init_brain

    init_brain(sample_repo, scopes=["apps/shop"]).ctx.close()
    text = _config(sample_repo)
    assert "# [embed]" in text and "# [enrich]" in text
    assert tomllib.loads(text)["project"]["languages"] == ["python"]


def test_old_config_gets_languages_without_losing_comments_or_removed_patterns(sample_repo):
    """A sprint 4 config: languages are added, `**/*.d.ts` is added, a default pattern the
    developer removed stays removed, and the comments survive."""
    from esworkflow.brain import init_brain

    brain = sample_repo / ".es"
    brain.mkdir(mode=0o700)
    old = (BRAINS / "sprint4.config.toml").read_text(encoding="utf-8")
    old = old.replace('    "**/build/**",\n', "").replace(
        "[cards]", "# my note about the cards\n[cards]"
    )
    (brain / "config.toml").write_text(old, encoding="utf-8")
    init_brain(sample_repo).ctx.close()
    text = _config(sample_repo)
    project = tomllib.loads(text)["project"]
    assert project["languages"] == ["python"]
    assert "**/*.d.ts" in project["exclude"]
    assert "**/build/**" not in project["exclude"]
    assert "# my note about the cards" in text and "# [embed]" in text


def test_install_hint_then_init_again_enables_the_language(sample_repo, monkeypatch):
    """First run without the parser: Python only, and the hint. After the install (here: the
    parser available again), `es init` again adds the languages the first run skipped."""
    pytest.importorskip("tree_sitter")
    from esworkflow.brain import init_brain
    from esworkflow.graph.lang import treesitter

    scopes = ["apps/shop", "apps/shop-web"]
    treesitter.clear_caches()
    with monkeypatch.context() as patch:
        for grammar in treesitter.GRAMMARS:
            patch.setitem(treesitter._available, grammar, False)
        first = init_brain(sample_repo, scopes=scopes)
        first.ctx.close()
    treesitter.clear_caches()
    assert first.ctx.config.languages == ("python",)
    assert any("then run es init again" in m for m in first.messages)

    second = init_brain(sample_repo)
    second.ctx.close()
    assert set(second.ctx.config.languages) == {"python", "typescript", "javascript"}
    assert tomllib.loads(_config(sample_repo))["project"]["languages"] == list(
        second.ctx.config.languages
    )
    assert second.index_report.skipped == {}
    assert any("added javascript, typescript" in m for m in second.messages)


@needs_extra
def test_a_language_removed_on_purpose_stays_removed(sample_repo):
    from esworkflow import config as config_mod
    from esworkflow.brain import init_brain

    init_brain(sample_repo, scopes=["apps/shop", "apps/shop-web"]).ctx.close()
    path = sample_repo / ".es" / "config.toml"
    config_mod.set_value(path, "project", "languages", ["python", "typescript"])
    again = init_brain(sample_repo)
    again.ctx.close()
    assert again.ctx.config.languages == ("python", "typescript")


@needs_extra
def test_sync_removes_the_files_of_a_disabled_language(sample_repo):
    from esworkflow import config as config_mod
    from esworkflow.brain import init_brain, open_ctx
    from esworkflow.graph.index import sync_with_git

    init_brain(sample_repo, scopes=["apps/shop", "apps/shop-web"]).ctx.close()
    config_mod.set_value(
        sample_repo / ".es" / "config.toml", "project", "languages", ["python", "typescript"]
    )
    ctx = open_ctx(sample_repo)
    try:
        sync_with_git(ctx)
        langs = {r[0] for r in ctx.conn.execute("SELECT DISTINCT language FROM files")}
        assert langs == {"python", "typescript"}
        current = ctx.conn.execute(
            "SELECT count(*) FROM node_versions WHERE valid_to IS NULL AND path LIKE '%.js%'"
        ).fetchone()[0]
        assert current == 0
    finally:
        ctx.conn.close()


@needs_extra
def test_an_edit_to_a_file_of_a_disabled_language_removes_it(sample_repo):
    from esworkflow import config as config_mod
    from esworkflow.brain import init_brain, open_ctx
    from esworkflow.graph.index import index_files

    init_brain(sample_repo, scopes=["apps/shop", "apps/shop-web"]).ctx.close()
    config_mod.set_value(sample_repo / ".es" / "config.toml", "project", "languages", ["python"])
    ctx = open_ctx(sample_repo)
    try:
        report = index_files(ctx, ["apps/shop-web/src/money.ts"], session_id="s-1")
        assert "src.money.formatPrice" in report.deleted
        assert not ctx.conn.execute(
            "SELECT 1 FROM files WHERE path = 'apps/shop-web/src/money.ts'"
        ).fetchone()
    finally:
        ctx.conn.close()


def test_a_python_only_exclude_does_not_hide_other_files_of_the_folder(brain):
    """`**/legacy/*.py` leaves out the Python files of `legacy/`, not the folder."""
    import dataclasses

    from esworkflow.graph.index import scan

    legacy = brain.repo / "apps/shop/legacy"
    legacy.mkdir()
    (legacy / "old.py").write_text("def old():\n    return 1\n")
    (legacy / "old.ts").write_text("export function old() { return 1; }\n")
    ctx = brain.ctx
    ctx.config = dataclasses.replace(
        ctx.config,
        exclude=(*ctx.config.exclude, "**/legacy/*.py"),
        languages=("python", "typescript"),
    )
    found = scan(ctx)
    assert "apps/shop/legacy/old.py" not in found.files
    assert found.by_language.get("typescript", 0) >= 1  # the walk entered the folder
    ctx.config = dataclasses.replace(ctx.config, exclude=(*ctx.config.exclude, "**/legacy/**"))
    assert not [p for p in scan(ctx).files if "/legacy/" in p]


def test_review_offers_no_pytest_command_for_typescript_tests(sample_repo):
    pytest.importorskip("tree_sitter")
    from esworkflow.brain import init_brain, open_ctx
    from esworkflow.review.review import pytest_target

    init_brain(sample_repo, scopes=["apps/shop", "apps/shop-web"]).ctx.close()
    ctx = open_ctx(sample_repo)
    try:
        test_ts = ctx.conn.execute(
            "SELECT node_id FROM node_versions WHERE valid_to IS NULL "
            "AND path = 'apps/shop-web/tests/cart.test.ts' AND node_id NOT LIKE '%.%.%'"
        ).fetchone()[0]
        assert test_ts == "tests.cart_test~ts"
        (sample_repo / "apps/shop-web/tests/cart.test.ts").write_text(
            "export function sumCart() { return 1; }\n"
        )
        from esworkflow.graph.index import index_files

        assert f"{test_ts}.sumCart" in index_files(ctx, ["apps/shop-web/tests/cart.test.ts"]).added
        assert pytest_target(ctx, f"{test_ts}.sumCart") is None
        python_test = ctx.conn.execute(
            "SELECT id FROM nodes WHERE language = 'python' AND kind = 'function' "
            "AND id LIKE '%test_%' LIMIT 1"
        ).fetchone()[0]
        assert pytest_target(ctx, python_test) is not None
    finally:
        ctx.conn.close()
