import math

import pytest

from esworkflow.embed.client import EmbedClient, EmbedError, cosine_from_distance, cut


def client(server, **kw):
    cfg = {"base_url": server.url, "model": "fake", **kw.pop("cfg", {})}
    return EmbedClient(cfg, sleep=lambda s: None, **kw)


def test_batching_and_order(embed_server):
    c = client(embed_server, batch_size=2)
    texts = ["alpha beta", "gamma", "alpha beta gamma", "delta", "epsilon"]
    vectors = c.embed(texts)
    assert len(vectors) == 5 and embed_server.requests == 3
    # results follow the input order although the server returns them reversed
    same = c.embed(["alpha beta"])[0]
    assert vectors[0] == pytest.approx(same)
    assert all(math.isclose(sum(x * x for x in v), 1.0, rel_tol=1e-9) for v in vectors)


def test_probe(embed_server):
    assert client(embed_server).probe() == 64


def test_retry_on_500_then_success(embed_server):
    embed_server.fail_next = 2
    waits = []
    c = EmbedClient({"base_url": embed_server.url, "model": "fake"}, sleep=waits.append)
    assert len(c.embed(["x"])) == 1
    assert waits == [1, 4] and embed_server.requests == 3


def test_gives_up_after_retries(embed_server):
    embed_server.fail_next = 10
    with pytest.raises(EmbedError, match="after 4 attempts"):
        client(embed_server).embed(["x"])
    assert embed_server.requests == 4


def test_401_fails_without_retry(embed_server, monkeypatch):
    embed_server.require_key = "secret-key"
    monkeypatch.setenv("EMBED_TEST_KEY", "wrong")
    c = client(embed_server, cfg={"api_key_env": "EMBED_TEST_KEY"})
    with pytest.raises(EmbedError, match="HTTP 401") as err:
        c.embed(["x"])
    assert embed_server.requests == 1
    assert "wrong" not in str(err.value)
    monkeypatch.setenv("EMBED_TEST_KEY", "secret-key")
    assert len(client(embed_server, cfg={"api_key_env": "EMBED_TEST_KEY"}).embed(["x"])) == 1


def test_missing_key_variable(embed_server, monkeypatch):
    monkeypatch.delenv("EMBED_MISSING_KEY", raising=False)
    with pytest.raises(EmbedError, match="EMBED_MISSING_KEY is not set"):
        client(embed_server, cfg={"api_key_env": "EMBED_MISSING_KEY"})


def test_server_down():
    c = EmbedClient(
        {"base_url": "http://127.0.0.1:9/v1", "model": "x"}, sleep=lambda s: None, timeout=0.5
    )
    with pytest.raises(EmbedError, match="ConnectError|attempts"):
        c.embed(["x"])


def test_helpers():
    assert cut("x" * 10_000) == "x" * 8_000
    assert cosine_from_distance(0.0) == 1.0
    assert cosine_from_distance(math.sqrt(2)) == pytest.approx(0.0)


def test_query_and_document_prefixes(embed_server):
    cfg = {
        "query_prefix": "task: search result | query: ",
        "document_prefix": "title: none | text: ",
    }
    c = client(embed_server, cfg=cfg)
    c.embed(["def f(): pass"])
    c.embed(["where is f"], as_query=True)
    assert embed_server.inputs == [
        "title: none | text: def f(): pass",
        "task: search result | query: where is f",
    ]


def test_max_input_tokens_per_model(embed_server):
    c = client(embed_server, cfg={"max_input_tokens": 10})
    c.embed(["y" * 200])
    assert embed_server.inputs[-1] == "y" * 40
