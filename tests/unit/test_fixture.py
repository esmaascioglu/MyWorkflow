from tests.conftest import git


def test_sample_repo_is_clean_git_repo(sample_repo):
    assert (sample_repo / ".git").is_dir()
    assert git(sample_repo, "rev-list", "--count", "HEAD").strip() == "1"
    assert git(sample_repo, "status", "--porcelain") == ""
    assert (sample_repo / "apps/shop/shop/pricing/rules.py").is_file()
