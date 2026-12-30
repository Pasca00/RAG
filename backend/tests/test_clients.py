import json

import httpx
import pytest

from reziai.inference.embeddings import (
    EMBEDDING_DIM,
    EmbeddingError,
    OpenAIEmbedder,
    to_pgvector,
)
from reziai.retrieval.rerank import RerankError, TeiReranker


def _client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_embedder_returns_vectors_in_input_order():
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert request.url.path == "/v1/embeddings"
        assert body["model"] == "bge-m3"
        data = [{"index": i, "embedding": [float(i)] * EMBEDDING_DIM} for i in range(len(body["input"]))]
        return httpx.Response(200, json={"data": list(reversed(data))})

    embedder = OpenAIEmbedder("http://x/v1/", "bge-m3", client=_client(handler))
    vectors = embedder.embed(["a", "b"])
    assert [v[0] for v in vectors] == [0.0, 1.0]


def test_embedder_rejects_wrong_dimension():
    handler = lambda r: httpx.Response(200, json={"data": [{"index": 0, "embedding": [0.1] * 768}]})
    with pytest.raises(EmbeddingError, match="dim"):
        OpenAIEmbedder("http://x/v1", "nomic", client=_client(handler)).embed(["a"])


def test_embedder_wraps_http_errors():
    handler = lambda r: httpx.Response(500, text="boom")
    with pytest.raises(EmbeddingError):
        OpenAIEmbedder("http://x/v1", "bge-m3", client=_client(handler)).embed(["a"])


def test_to_pgvector_literal():
    assert to_pgvector([1, 0.5, -2]) == "[1.0,0.5,-2.0]"


def test_reranker_maps_scores_back_to_input_order():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/rerank"
        return httpx.Response(200, json=[{"index": 1, "score": 0.9}, {"index": 0, "score": 0.1}])

    assert TeiReranker("http://tei", client=_client(handler)).rerank("q", ["a", "b"]) == [0.1, 0.9]


def test_reranker_missing_index_is_an_error():
    handler = lambda r: httpx.Response(200, json=[{"index": 0, "score": 0.5}])
    with pytest.raises(RerankError):
        TeiReranker("http://tei", client=_client(handler)).rerank("q", ["a", "b"])
