"""Starting a local embedding server that is down (`start_command`)."""

import os
import socket
import sys

import pytest

from esworkflow.embed import server
from tests.conftest import use_fake_model


class FakePopen:
    """Records launches; `on_launch` runs after each one (e.g. to bring the server up)."""

    def __init__(self, on_launch=None, error: Exception | None = None):
        self.calls: list[list[str]] = []
        self.kwargs: list[dict] = []
        self.on_launch = on_launch
        self.error = error

    def __call__(self, args, **kwargs):
        if self.error is not None:
            raise self.error
        self.calls.append(list(args))
        self.kwargs.append(kwargs)
        if self.on_launch:
            self.on_launch()


class Servers:
    """`up` for ensure_running: which base URLs answer."""

    def __init__(self):
        self.live: set[str] = set()

    def __call__(self, base_url: str) -> bool:
        return base_url in self.live


def configure(brain, key, base_url, command, *, role="code"):
    from esworkflow import config as config_mod

    path = brain.repo / ".es" / "config.toml"
    config_mod.set_value(path, f"embed.models.{key}", "base_url", base_url)
    config_mod.set_value(path, f"embed.models.{key}", "model", f"{key}-model")
    if command is not None:
        config_mod.set_value(path, f"embed.models.{key}", "start_command", command)
    config_mod.set_value(path, "embed", role, key)
    brain.ctx.config = config_mod.load_file(path)


def run(brain, popen, up, **kw):
    kw.setdefault("wait_seconds", 1)
    return server.ensure_running(brain.ctx, popen=popen, up=up, sleep=lambda s: None, **kw)


# ---- helpers -----------------------------------------------------------------------------


def test_start_command_forms(monkeypatch):
    monkeypatch.setenv("HOME", "/home/dev")
    assert server.start_command({}) is None
    assert server.start_command({"start_command": ""}) is None
    assert server.start_command({"start_command": ["a", 1]}) == ["a", "1"]
    assert server.start_command({"start_command": "~/bin/srv start --port 80"}) == [
        "/home/dev/bin/srv",
        "start",
        "--port",
        "80",
    ]


def test_is_local():
    assert server.is_local("http://127.0.0.1:8081/v1")
    assert server.is_local("http://localhost:8081/v1")
    assert server.is_local("http://[::1]:8081/v1")
    assert not server.is_local("https://api.example-provider.com/v1")


def test_is_up_against_a_real_socket(embed_server):
    assert server.is_up(embed_server.url)  # any HTTP answer counts (the fake has no GET route)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    assert not server.is_up(f"http://127.0.0.1:{port}/v1", timeout=0.5)


# ---- ensure_running ----------------------------------------------------------------------


def test_no_roles_does_nothing(brain):
    popen = FakePopen()
    assert run(brain, popen, Servers()) == []
    assert popen.calls == []


def test_server_that_answers_is_left_alone(brain):
    configure(brain, "code-local", "http://127.0.0.1:8081/v1", ["srv"])
    up = Servers()
    up.live.add("http://127.0.0.1:8081/v1")
    popen = FakePopen()
    assert run(brain, popen, up) == []
    assert popen.calls == []


def test_model_without_start_command_is_left_alone(brain):
    configure(brain, "code-local", "http://127.0.0.1:8081/v1", None)
    popen = FakePopen()
    assert run(brain, popen, Servers()) == []
    assert popen.calls == []


def test_down_server_is_started_detached_and_awaited(brain):
    url = "http://127.0.0.1:8081/v1"
    configure(brain, "code-local", url, [sys.executable, "-c", "pass"])
    up = Servers()
    popen = FakePopen(on_launch=lambda: up.live.add(url))
    lines = run(brain, popen, up)
    assert lines == ["code-local: started the embedding server"]
    assert popen.calls == [[sys.executable, "-c", "pass"]]
    kwargs = popen.kwargs[0]
    assert kwargs["start_new_session"] is True and kwargs["cwd"] == brain.ctx.root
    log = (brain.ctx.brain / "logs" / "embed-server.log").read_text()
    assert "start:" in log


def test_one_command_for_two_roles_runs_once(brain):
    code, text = "http://127.0.0.1:8081/v1", "http://127.0.0.1:8082/v1"
    command = [sys.executable, "-c", "pass"]
    configure(brain, "code-local", code, command, role="code")
    configure(brain, "text-local", text, command, role="text")
    up = Servers()
    popen = FakePopen(on_launch=lambda: up.live.update({code, text}))
    lines = run(brain, popen, up)
    assert len(popen.calls) == 1
    assert lines == ["code-local: started the embedding server"]


def test_remote_server_is_never_started(brain):
    configure(brain, "hosted", "https://api.example-provider.com/v1", ["srv"])
    popen = FakePopen()
    lines = run(brain, popen, Servers())
    assert popen.calls == []
    assert lines == [
        "hosted: not started, https://api.example-provider.com/v1 is not on this machine"
    ]


def test_recent_start_is_not_repeated(brain):
    configure(brain, "code-local", "http://127.0.0.1:8081/v1", [sys.executable, "-c", "pass"])
    popen = FakePopen()
    first = run(brain, popen, Servers(), wait_seconds=0)
    second = run(brain, popen, Servers(), wait_seconds=0)
    assert len(popen.calls) == 1  # the second call waits for the first start instead
    assert "did not answer" in first[-1] and "did not answer" in second[-1]


def test_start_after_the_grace_period_runs_again(brain):
    configure(brain, "code-local", "http://127.0.0.1:8081/v1", [sys.executable, "-c", "pass"])
    popen = FakePopen()
    run(brain, popen, Servers(), wait_seconds=0)
    stamp = next((brain.ctx.brain / "run").glob("embed-start-*"))
    old = stamp.stat().st_mtime - server.START_GRACE_SECONDS - 5
    os.utime(stamp, (old, old))
    run(brain, popen, Servers(), wait_seconds=0)
    assert len(popen.calls) == 2


def test_missing_program_is_reported(brain):
    configure(brain, "code-local", "http://127.0.0.1:8081/v1", ["no-such-embed-server-xyz"])
    popen = FakePopen()
    lines = run(brain, popen, Servers())
    assert popen.calls == []
    assert lines == ["code-local: start_command program 'no-such-embed-server-xyz' is not on PATH"]


def test_launch_error_never_raises(brain):
    configure(brain, "code-local", "http://127.0.0.1:8081/v1", [sys.executable])
    popen = FakePopen(error=PermissionError("denied"))
    lines = run(brain, popen, Servers())
    assert lines == ["code-local: start_command failed: PermissionError: denied"]


def test_explicit_keys_need_no_role(brain, embed_server):
    use_fake_model(brain, embed_server, key="other", active=False, start_command=["srv"])
    popen = FakePopen()
    assert run(brain, popen, Servers()) == []  # no role: nothing by default
    lines = run(brain, popen, Servers(), keys=["other"], wait_seconds=0)
    assert any(line.startswith("other: start_command program") for line in lines)


@pytest.mark.parametrize("bad", [None, 5, {"a": 1}])
def test_unusable_start_command_values(bad):
    assert server.start_command({"start_command": bad}) is None
