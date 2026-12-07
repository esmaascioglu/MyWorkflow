"""`es embed run` starts a local embedding server that is down, with `start_command`."""

import os
import signal
import socket
import sys
import time
from pathlib import Path

import pytest
from click.testing import CliRunner

from esworkflow import config as config_mod
from esworkflow.cli import cli
from esworkflow.embed import store

FAKE = Path(__file__).resolve().parents[1] / "fakes" / "embed_server.py"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.mark.skipif(not store.available()[0], reason="sqlite-vec cannot load")
def test_embed_run_starts_the_server(brain, tmp_path, monkeypatch):
    port = free_port()
    pid_file = tmp_path / "fake.pid"
    path = brain.repo / ".es" / "config.toml"
    config_mod.set_value(path, "embed.models.auto", "base_url", f"http://127.0.0.1:{port}/v1")
    config_mod.set_value(path, "embed.models.auto", "model", "auto-model")
    config_mod.set_value(
        path,
        "embed.models.auto",
        "start_command",
        [sys.executable, str(FAKE), str(port), str(pid_file)],
    )
    config_mod.set_value(path, "embed", "active", "auto")
    monkeypatch.chdir(brain.repo)
    try:
        result = CliRunner().invoke(cli, ["embed", "run"], catch_exceptions=False)
        assert result.exit_code == 0, result.output
        assert "auto: started the embedding server" in result.output
        assert "model auto:" in result.output and " 0 failed" in result.output
        again = CliRunner().invoke(cli, ["embed", "run"], catch_exceptions=False)
        assert "started" not in again.output  # it answers now: no second start
    finally:
        for _ in range(50):
            if pid_file.exists() and pid_file.read_text():
                os.kill(int(pid_file.read_text()), signal.SIGTERM)
                break
            time.sleep(0.1)


def test_mcp_server_start_asks_for_the_servers(brain, monkeypatch):
    from esworkflow.embed import server as server_mod
    from esworkflow.mcp import server as mcp_server

    calls = []
    monkeypatch.setattr(
        server_mod, "ensure_running", lambda ctx, keys=None, **kw: calls.append(kw) or []
    )
    monkeypatch.setenv("ES_MCP_CWD", str(brain.repo))
    mcp_server._start_embed_servers()
    assert calls == [{"wait_seconds": 120}]


def test_mcp_server_start_logs_what_it_did(brain, monkeypatch):
    from esworkflow.embed import server as server_mod
    from esworkflow.mcp import server as mcp_server
    from esworkflow.mcp import tools

    monkeypatch.setattr(
        server_mod, "ensure_running", lambda ctx, keys=None, **kw: ["code: started it"]
    )
    monkeypatch.setattr(tools.log, "handlers", [])  # the logger is per process: one brain
    monkeypatch.setenv("ES_MCP_CWD", str(brain.repo))
    mcp_server._start_embed_servers()
    log = (brain.ctx.brain / "logs" / "mcp.log").read_text()
    assert "embedding server: code: started it" in log


def test_mcp_server_start_without_brain_is_quiet(tmp_path, monkeypatch):
    from esworkflow.mcp import server as mcp_server

    monkeypatch.setenv("ES_MCP_CWD", str(tmp_path))
    mcp_server._start_embed_servers()  # no repository, no brain: nothing happens, no error


def test_jobs_run_starts_servers_only_for_embedding_work(brain, monkeypatch):
    from esworkflow import jobs
    from esworkflow.embed import server as server_mod

    calls = []
    monkeypatch.setattr(
        server_mod, "ensure_running", lambda ctx, keys=None, **kw: calls.append(keys) or []
    )
    monkeypatch.setattr(jobs, "run_with_lock", lambda *a, **kw: jobs.WorkerReport())
    monkeypatch.chdir(brain.repo)
    brain.db.execute("DELETE FROM jobs")
    jobs.enqueue(brain.ctx, "enrich", "all")
    CliRunner().invoke(cli, ["jobs", "run"], catch_exceptions=False)
    assert calls == []
    jobs.enqueue(brain.ctx, "embed", "all")
    CliRunner().invoke(cli, ["jobs", "run"], catch_exceptions=False)
    assert calls == [None]
