"""Shared fixtures: a copy of the sample project in a fresh git repository."""

from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest

FIXTURE = Path(__file__).parent / "fixtures" / "sample_repo"


def git(repo: Path, *args: str) -> str:
    """Run git in `repo` with settings that do not depend on the developer's global config."""
    result = subprocess.run(
        ["git", "-c", "commit.gpgsign=false", "-c", "core.hooksPath=", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout


@pytest.fixture(autouse=True)
def isolated_home(tmp_path_factory, monkeypatch):
    """Skills are installed at user level: never touch the developer's real home folder."""
    home = tmp_path_factory.mktemp("home")
    monkeypatch.setenv("HOME", str(home))
    return home


@pytest.fixture
def sample_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    shutil.copytree(FIXTURE, repo, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.name", "Test User")
    git(repo, "config", "user.email", "test@example.invalid")
    git(repo, "config", "commit.gpgsign", "false")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "initial")
    return repo


@dataclass
class Brain:
    repo: Path
    db: object
    config: object
    ctx: object


@pytest.fixture
def brain(sample_repo: Path):
    from esworkflow.brain import init_brain, open_ctx

    init_brain(sample_repo, scopes=["apps/shop"]).ctx.close()
    ctx = open_ctx(sample_repo)
    try:
        yield Brain(repo=sample_repo, db=ctx.conn, config=ctx.config, ctx=ctx)
    finally:
        ctx.conn.close()


@pytest.fixture
def embed_server():
    from tests.fakes.embed_server import FakeEmbedServer

    server = FakeEmbedServer().start()
    try:
        yield server
    finally:
        server.stop()


def use_fake_model(brain, server, key: str = "fake", active: bool = True, **extra) -> None:
    """Point the brain at a fake embedding server (config file and the open context)."""
    from esworkflow import config as config_mod

    path = brain.repo / ".es" / "config.toml"
    config_mod.set_value(path, f"embed.models.{key}", "base_url", server.url)
    config_mod.set_value(path, f"embed.models.{key}", "model", f"{key}-model")
    for name, value in extra.items():
        config_mod.set_value(path, f"embed.models.{key}", name, value)
    if active:
        config_mod.set_value(path, "embed", "active", key)
    brain.ctx.config = config_mod.load_file(path)
