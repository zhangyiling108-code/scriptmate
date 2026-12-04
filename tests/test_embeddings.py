import asyncio
import json

import httpx
import pytest

from cmm.cache import FileCache
from cmm.config import EmbeddingSettings
from cmm.embeddings import EmbeddingClient


def settings(**overrides):
    values = {"model": "text-embedding-v4", "base_url": "https://embed.example.org/v1/", "api_key": "test-only", "batch_size": 2, "max_retries": 0}
    values.update(overrides)
    return EmbeddingSettings(**values)


def install(monkeypatch, handler):
    monkeypatch.setattr("cmm.embeddings.build_async_client", lambda **kwargs: httpx.AsyncClient(transport=httpx.MockTransport(handler)))


def test_embedding_client_batches_sorts_and_authenticates(monkeypatch):
    requests = []

    def handler(request):
        body = json.loads(request.content)
        requests.append((str(request.url), request.headers.get("authorization"), body))
        # Return in reverse order to prove the client sorts by index.
        data = [{"index": index, "embedding": [float(len(text)), float(index)]} for index, text in enumerate(body["input"])]
        return httpx.Response(200, json={"data": list(reversed(data))})

    install(monkeypatch, handler)
    vectors = asyncio.run(EmbeddingClient(settings()).embed(["a", "bb", "ccc"]))
    assert vectors == [[1.0, 0.0], [2.0, 1.0], [3.0, 0.0]]
    assert [len(body["input"]) for _, _, body in requests] == [2, 1]
    assert all(url == "https://embed.example.org/v1/embeddings" for url, _, _ in requests)
    assert all(auth == "Bearer test-only" for _, auth, _ in requests)
    assert requests[0][2]["model"] == "text-embedding-v4"


def test_embedding_client_omits_auth_without_key(monkeypatch):
    seen = []

    def handler(request):
        seen.append(request.headers.get("authorization"))
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [1.0]}]})

    install(monkeypatch, handler)
    asyncio.run(EmbeddingClient(settings(api_key="", base_url="http://localhost:11434/v1")).embed(["a"]))
    assert seen == [None]


def test_embedding_client_caches_per_text(tmp_path, monkeypatch):
    inputs = []

    def handler(request):
        body = json.loads(request.content)
        inputs.append(body["input"])
        return httpx.Response(200, json={"data": [{"index": index, "embedding": [1.0, 2.0]} for index, _ in enumerate(body["input"])]})

    install(monkeypatch, handler)
    client = EmbeddingClient(settings(), FileCache(str(tmp_path)))
    asyncio.run(client.embed(["a", "b"]))
    asyncio.run(client.embed(["b", "c"]))
    assert inputs == [["a", "b"], ["c"]]


@pytest.mark.parametrize("payload", [
    {"data": []},
    {"data": [{"index": 0, "embedding": []}]},
    {"data": [{"index": 0, "embedding": ["x"]}]},
    {"data": [{"index": 0, "embedding": [float("nan")]}]},
    {"unexpected": True},
])
def test_embedding_client_rejects_malformed_responses(monkeypatch, payload):
    def handler(request):
        return httpx.Response(200, content=json.dumps(payload, allow_nan=True), headers={"content-type": "application/json"})

    install(monkeypatch, handler)
    with pytest.raises(ValueError):
        asyncio.run(EmbeddingClient(settings()).embed(["a"]))


def test_embedding_client_requires_model_and_url():
    with pytest.raises(ValueError):
        EmbeddingClient(EmbeddingSettings(model="", base_url=""))
