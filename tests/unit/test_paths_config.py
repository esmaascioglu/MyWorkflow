import os
from pathlib import Path

import pytest

from esworkflow import config, gitutil, paths
from tests.conftest import git


def real(p: Path) -> Path:
    return Path(os.path.realpath(p))


def test_brain_dir_from_root_nested_and_worktree(sample_repo, tmp_path):
    expected = real(sample_repo) / ".es"
    assert paths.brain_dir(sample_repo) == expected
    assert paths.brain_dir(sample_repo / "apps" / "shop" / "shop") == expected

    wt = tmp_path / "wt"
    git(sample_repo, "worktree", "add", "-q", "-b", "feature", str(wt))
    assert paths.brain_dir(wt) == expected
    assert paths.brain_dir(wt / "apps" / "shop") == expected
    assert real(paths.worktree_root(wt)) == real(wt)


def test_find_brain_walks_up_and_follows_worktrees(sample_repo, tmp_path):
    assert paths.find_brain(sample_repo / "apps") is None
    (sample_repo / ".es").mkdir()
    assert paths.find_brain(sample_repo / "apps" / "shop") == real(sample_repo) / ".es"
    wt = tmp_path / "wt"
    git(sample_repo, "worktree", "add", "-q", "-b", "feature", str(wt))
    assert paths.find_brain(wt / "apps") == real(sample_repo) / ".es"
    assert paths.brain_exists(sample_repo)


def test_find_brain_outside_any_repo(tmp_path):
    assert paths.find_brain(tmp_path) is None


def test_not_a_git_repo(tmp_path):
    with pytest.raises(gitutil.NotAGitRepo):
        gitutil.toplevel(tmp_path)


def test_rel(sample_repo):
    assert paths.rel(sample_repo / "apps/shop/shop/utils.py", sample_repo) == (
        "apps/shop/shop/utils.py"
    )
    assert paths.rel("apps/shop/x.py", sample_repo) == "apps/shop/x.py"
    with pytest.raises(paths.OutsideRepo):
        paths.rel("/etc/passwd", sample_repo)


def test_ensure_excluded_is_idempotent(sample_repo):
    assert paths.ensure_excluded(sample_repo) is True
    assert paths.ensure_excluded(sample_repo) is False
    exclude = sample_repo / ".git" / "info" / "exclude"
    lines = exclude.read_text().splitlines()
    assert lines.count(".es/") == 1
    assert not (sample_repo / ".gitignore").exists()


def test_status_clean_after_brain_folder(sample_repo):
    paths.ensure_excluded(sample_repo)
    (sample_repo / ".es").mkdir()
    (sample_repo / ".es" / "brain.db").write_text("x")
    assert git(sample_repo, "status", "--porcelain") == ""


def test_git_helpers(sample_repo):
    assert gitutil.current_branch(sample_repo) == "main"
    sha = gitutil.head_sha(sample_repo)
    assert sha and len(sha) == 40
    assert gitutil.changed_files(sample_repo) == []
    (sample_repo / "apps/shop/shop/utils.py").write_text("x = 1\n")
    (sample_repo / "apps/shop/new.py").write_text("y = 2\n")
    assert gitutil.changed_files(sample_repo / "apps") == [
        "apps/shop/new.py",
        "apps/shop/shop/utils.py",
    ]
    assert "def clamp" in gitutil.show_file(sample_repo, "HEAD", "apps/shop/shop/utils.py")
    assert gitutil.show_file(sample_repo, "HEAD", "apps/shop/new.py") is None
    git(sample_repo, "add", "apps/shop/new.py")
    assert gitutil.staged_files(sample_repo) == ["apps/shop/new.py"]


def test_head_sha_without_commits(tmp_path):
    git(tmp_path, "init", "-q", "-b", "main")
    assert gitutil.head_sha(tmp_path) is None
    assert gitutil.current_branch(tmp_path) == "main"


def test_config_round_trip_keeps_unknown_keys(tmp_path):
    cfg, _ = config.default_config(tmp_path, ["apps/shop"])
    assert cfg.scope == ("apps/shop",)
    assert cfg.source_roots == ("apps/shop",)
    path = tmp_path / "config.toml"
    config.save_file(path, cfg)
    text = path.read_text()
    path.write_text(text + "\n[future]\nanswer = 42\n")
    data = path.read_text().replace("approval_minutes = 10", 'approval_minutes = 10\nextra = "x"')
    path.write_text(data)
    loaded = config.load_file(path)
    assert loaded.scope == ("apps/shop",)
    config.save_file(path, loaded)
    again = config.load_file(path)
    assert again.raw["future"] == {"answer": 42}
    assert again.raw["guard"]["extra"] == "x"
    assert again == loaded


def test_src_layout_adds_source_root(tmp_path):
    pkg = tmp_path / "svc" / "src" / "pkg"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("")
    cfg, messages = config.default_config(tmp_path, ["svc"])
    assert cfg.source_roots == ("svc/src", "svc")
    assert messages and "svc/src" in messages[0]


def test_fast_layout_matches_git(sample_repo, tmp_path):
    assert paths.fast_layout(sample_repo) is None  # no brain yet
    (sample_repo / ".es").mkdir()
    root, brain, branch = paths.fast_layout(sample_repo / "apps" / "shop")
    assert root == real(sample_repo) == real(paths.worktree_root(sample_repo))
    assert brain == paths.brain_dir(sample_repo)
    assert branch == gitutil.current_branch(sample_repo) == "main"
    git(sample_repo, "switch", "-q", "-c", "feature/x")
    assert paths.fast_layout(sample_repo)[2] == "feature/x"
    git(sample_repo, "switch", "-q", "--detach")
    assert paths.fast_layout(sample_repo)[2] == "HEAD" == gitutil.current_branch(sample_repo)
    wt = tmp_path / "wt"
    git(sample_repo, "worktree", "add", "-q", "-b", "other", str(wt))
    assert paths.fast_layout(wt) is None  # linked worktree: callers ask git


def test_optional_sections_written_commented(tmp_path):
    import tomllib

    cfg, _ = config.default_config(tmp_path, ["."])
    path = tmp_path / "config.toml"
    config.save_file(path, cfg, with_optional=True)
    text = path.read_text()
    assert "# [embed]" in text and "# [enrich]" in text
    data = tomllib.loads(text)
    assert "embed" not in data
    loaded = config.load_file(path)
    assert loaded.embed_active == "" and loaded.rrf_k == 60 and loaded.graph_boost == 0.15
    assert loaded.enrich_enabled is False and loaded.enrich_command[:2] == ["claude", "-p"]
    assert loaded.stale_similarity_threshold == 0.0 and loaded.embed_batch_size == 32


def test_set_value_keeps_comments(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(
        '# mine\n[embed]\nactive = ""  # keep me\nbatch_size = 8\n\n'
        '[embed.models.local]\nbase_url = "http://x/v1"\nmodel = "m"\n'
    )
    config.set_value(path, "embed", "active", "local")
    text = path.read_text()
    assert text.startswith('# mine\n[embed]\nactive = "local"')
    cfg = config.load_file(path)
    assert cfg.embed_active == "local" and cfg.embed_batch_size == 8
    assert cfg.embed_models == {"local": {"base_url": "http://x/v1", "model": "m"}}
    config.set_value(path, "search", "rrf_k", "60")
    assert config.load_file(path).section("search") == {"rrf_k": "60"}
