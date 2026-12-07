import pytest

from esworkflow import secrets, sessions


def test_touch_and_end(brain):
    s = sessions.touch(brain.ctx, "s1", "claude")
    assert s.provider == "claude" and s.branch == "main" and s.ended_at is None
    sessions.end(brain.ctx, "s1")
    assert sessions.get(brain.ctx, "s1").ended_at is not None


def test_active_prefers_env(brain, monkeypatch):
    monkeypatch.setenv("ES_SESSION_ID", "from-env")
    s = sessions.active(brain.ctx, "claude")
    assert s.id == "from-env" and s.provider == "claude"


def test_active_newest_open_session_of_provider(brain, monkeypatch):
    monkeypatch.delenv("ES_SESSION_ID", raising=False)
    sessions.touch(brain.ctx, "old", "claude")
    sessions.touch(brain.ctx, "codex-1", "codex")
    brain.db.execute("UPDATE sessions SET last_seen_at = '2000-01-01T00:00:00Z' WHERE id='old'")
    sessions.touch(brain.ctx, "new", "claude")
    assert sessions.active(brain.ctx, "claude").id == "new"
    assert sessions.active(brain.ctx, "codex").id == "codex-1"
    sessions.end(brain.ctx, "new")
    fresh = sessions.active(brain.ctx, "claude")
    assert fresh.id.startswith("mcp-") and fresh.provider == "claude"


def test_active_creates_session_with_env_provider(brain, monkeypatch):
    monkeypatch.delenv("ES_SESSION_ID", raising=False)
    monkeypatch.setenv("ES_PROVIDER", "codex")
    s = sessions.active(brain.ctx)
    assert s.id.startswith("mcp-") and s.provider == "codex"


def test_stop_blocks_and_last_message(brain):
    sessions.touch(brain.ctx, "s1", "claude")
    assert sessions.add_stop_block(brain.ctx, "s1") == 1
    assert sessions.add_stop_block(brain.ctx, "s1") == 2
    sessions.set_last_message(brain.ctx, "s1", "done")
    assert sessions.get(brain.ctx, "s1").last_message == "done"


@pytest.mark.parametrize(
    "text, name",
    [
        ("-----BEGIN RSA PRIVATE KEY-----", "private key"),
        ("key AKIAABCDEFGHIJKLMNOP here", "AWS access key"),
        ("ghp_" + "a" * 36, "GitHub token"),
        ("use sk-abcdefghijklmnopqrstuvwx", "API key style"),
        ("api_key = hunter2hunter2", "assignment"),
        ("PASSWORD: correcthorse", "assignment"),
        ("blob " + "Ab1" * 15, "long opaque string"),
    ],
)
def test_secret_patterns(text, name):
    assert secrets.find_secret(text) == name


def test_not_secrets():
    assert secrets.find_secret("region adjustment runs only when the flag is on") is None
    assert secrets.find_secret("fixed in 13a0736ee67cb6df0d7a8b4599357a709cc7ed48") is None
    long_path = "apps/shop/shop/pricing/some_really_long_module_name_number_2/x"
    assert secrets.find_secret(f"see {long_path}") == "long opaque string"
    assert secrets.find_secret(f"see {long_path}", known=[long_path]) is None


def test_check_names_field():
    with pytest.raises(secrets.SecretFound) as err:
        secrets.check({"goal": "ok", "done": ["fine", "token: abcdefghijk"]})
    assert "done" in str(err.value) and "assignment" in str(err.value)
    assert "abcdefghijk" not in str(err.value)
