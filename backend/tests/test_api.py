from fastapi.testclient import TestClient

from reziai.main import app, get_retriever
from reziai.retrieval import ScoredChunk, SearchFilters, SearchResult


class FakeRetriever:
    def __init__(self) -> None:
        self.calls: list[tuple[str, SearchFilters, int]] = []

    def search(self, query: str, filters: SearchFilters = SearchFilters(), limit: int = 8):
        self.calls.append((query, filters, limit))
        chunk = ScoredChunk(7, "medicala", "Manual", ["Cardiologie"], 2, 3, "cuvânt " * 200, 0.4)
        return SearchResult(chunks=[chunk], mode="keyword_only", reranked=False)


def test_search_returns_capped_snippets_and_passes_filters():
    fake = FakeRetriever()
    app.dependency_overrides[get_retriever] = lambda: fake
    try:
        response = TestClient(app).get(
            "/api/v1/search",
            params={"q": "insuficienta", "document": ["medicala", "chirurgie"],
                    "chapter": ["Cardiologie"], "page_from": 2, "limit": 5},
        )
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200
    body = response.json()
    assert body["mode"] == "keyword_only"
    hit = body["hits"][0]
    assert hit["document_code"] == "medicala" and hit["page_start"] == 2
    assert len(hit["snippet"]) <= 301 and hit["snippet"].endswith("…")
    assert fake.calls == [
        ("insuficienta", SearchFilters(("medicala", "chirurgie"), ("Cardiologie",), 2, None), 5)
    ]


def test_search_validates_query():
    app.dependency_overrides[get_retriever] = FakeRetriever
    try:
        client = TestClient(app)
        assert client.get("/api/v1/search", params={"q": "a"}).status_code == 422
        assert client.get("/api/v1/search", params={"q": "   "}).status_code == 422
        assert client.get("/api/v1/search", params={"q": "ab", "limit": 51}).status_code == 422
    finally:
        app.dependency_overrides.clear()


def test_liveness():
    assert TestClient(app).get("/health/live").json() == {"status": "ok"}
