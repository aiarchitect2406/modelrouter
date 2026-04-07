"""Unit tests for semantic_cache.py — Firestore Vector Search caching."""

import math
from unittest.mock import MagicMock, patch, call

import pytest


def _make_embedding(dim=8, seed=1.0):
    """Create a unit-normalised embedding vector for testing."""
    raw = [seed * (i + 1) for i in range(dim)]
    norm = math.sqrt(sum(x * x for x in raw))
    return [x / norm for x in raw]


def _cosine(v1, v2):
    dot = sum(a * b for a, b in zip(v1, v2))
    n1 = math.sqrt(sum(a * a for a in v1))
    n2 = math.sqrt(sum(b * b for b in v2))
    return dot / (n1 * n2) if n1 and n2 else 0.0


@pytest.fixture
def cache(tmp_path):
    """Return a SemanticCache instance with Firestore and GenAI clients mocked out."""
    with patch("semantic_cache.firestore.Client") as mock_fs_cls, \
         patch("semantic_cache.genai.Client") as mock_genai_cls:

        mock_db = MagicMock()
        mock_fs_cls.return_value = mock_db

        mock_genai = MagicMock()
        mock_genai_cls.return_value = mock_genai

        from semantic_cache import SemanticCache
        sc = SemanticCache("test-project", "us-central1")
        sc._mock_db = mock_db
        sc._mock_genai = mock_genai
        yield sc


def _setup_embedding(cache, embedding):
    """Configure mock GenAI to return a fixed embedding."""
    mock_embed_resp = MagicMock()
    mock_embed_resp.embeddings = [MagicMock(values=embedding)]
    cache._mock_genai.models.embed_content.return_value = mock_embed_resp


def _setup_firestore_hit(cache, stored_embedding, response_text):
    """Configure Firestore to return one matching document."""
    mock_doc = MagicMock()
    mock_doc.to_dict.return_value = {
        "prompt": "cached prompt",
        "response": response_text,
        "embedding": MagicMock(value=stored_embedding),
    }
    mock_collection = MagicMock()
    mock_collection.find_nearest.return_value.stream.return_value = iter([mock_doc])
    cache._mock_db.collection.return_value = mock_collection
    return mock_collection


def _setup_firestore_miss(cache):
    """Configure Firestore to return no matching documents."""
    mock_collection = MagicMock()
    mock_collection.find_nearest.return_value.stream.return_value = iter([])
    cache._mock_db.collection.return_value = mock_collection
    return mock_collection


# ---------------------------------------------------------------------------
# lookup() tests
# ---------------------------------------------------------------------------

def test_cache_miss_returns_none(cache):
    """When Firestore returns no results, lookup returns None."""
    embedding = _make_embedding(seed=1.0)
    _setup_embedding(cache, embedding)
    _setup_firestore_miss(cache)

    result = cache.lookup("What is Python?")
    assert result is None


def test_cache_hit_above_threshold_returns_response(cache):
    """When nearest result has similarity ≥ threshold, return cached response."""
    embedding = _make_embedding(seed=1.0)
    _setup_embedding(cache, embedding)

    # Identical embedding → similarity = 1.0, always above 0.95 threshold
    _setup_firestore_hit(cache, stored_embedding=embedding, response_text="Python is a language.")

    result = cache.lookup("What is Python?")
    assert result == "Python is a language."


def test_cache_miss_below_threshold_returns_none(cache):
    """When similarity < threshold, lookup returns None even if a doc was found."""
    # Orthogonal unit vectors → cosine similarity = 0.0
    dim = 8
    query_embedding = [1.0] + [0.0] * (dim - 1)   # [1, 0, 0, 0, 0, 0, 0, 0]
    stored_embedding = [0.0, 1.0] + [0.0] * (dim - 2)  # [0, 1, 0, 0, 0, 0, 0, 0]
    sim = _cosine(query_embedding, stored_embedding)
    assert sim < 0.95, f"Test setup error: embeddings too similar ({sim})"

    _setup_embedding(cache, query_embedding)
    _setup_firestore_hit(cache, stored_embedding=stored_embedding, response_text="Wrong answer")

    result = cache.lookup("What is Python?", threshold=0.95)
    assert result is None


def test_lookup_custom_threshold(cache):
    """A lower threshold accepts embeddings that the default 0.95 would reject."""
    query_embedding = _make_embedding(seed=1.0)
    _setup_embedding(cache, query_embedding)

    # Slightly different embedding
    stored_embedding = _make_embedding(seed=1.05)
    sim = _cosine(query_embedding, stored_embedding)

    _setup_firestore_hit(cache, stored_embedding=stored_embedding, response_text="Cached answer")

    # High threshold → miss
    result_high = cache.lookup("query", threshold=0.9999)
    if sim < 0.9999:
        assert result_high is None

    # Low threshold → hit
    _setup_embedding(cache, query_embedding)
    _setup_firestore_hit(cache, stored_embedding=stored_embedding, response_text="Cached answer")
    result_low = cache.lookup("query", threshold=sim - 0.01)
    assert result_low == "Cached answer"


def test_lookup_handles_firestore_exception_gracefully(cache):
    """If Firestore raises, lookup returns None without crashing."""
    embedding = _make_embedding(seed=1.0)
    _setup_embedding(cache, embedding)

    mock_collection = MagicMock()
    mock_collection.find_nearest.side_effect = Exception("Firestore connection error")
    cache._mock_db.collection.return_value = mock_collection

    result = cache.lookup("Hello?")
    assert result is None  # error swallowed, not propagated


def test_lookup_handles_embedding_error_gracefully(cache):
    """If embedding call raises, lookup returns None without crashing."""
    cache._mock_genai.models.embed_content.side_effect = Exception("Embedding API error")

    result = cache.lookup("Hello?")
    assert result is None


# ---------------------------------------------------------------------------
# store() tests
# ---------------------------------------------------------------------------

def test_store_writes_to_firestore(cache):
    """store() generates an embedding and writes prompt + response to Firestore."""
    embedding = _make_embedding(seed=2.0)
    _setup_embedding(cache, embedding)

    mock_collection = MagicMock()
    mock_doc_ref = MagicMock()
    mock_collection.document.return_value = mock_doc_ref
    cache._mock_db.collection.return_value = mock_collection

    # SERVER_TIMESTAMP is a sentinel value — patch it at the module level
    with patch("google.cloud.firestore.SERVER_TIMESTAMP", "MOCK_SERVER_TIMESTAMP", create=True):
        cache.store("What is Python?", "Python is a programming language.")

    # Embedding API called once
    cache._mock_genai.models.embed_content.assert_called_once()

    # Firestore set called with expected fields
    mock_doc_ref.set.assert_called_once()
    written = mock_doc_ref.set.call_args.args[0]
    assert written["prompt"] == "What is Python?"
    assert written["response"] == "Python is a programming language."
    assert "embedding" in written
    assert "timestamp" in written


def test_store_handles_firestore_exception_gracefully(cache):
    """If Firestore raises during store, no exception propagates."""
    embedding = _make_embedding(seed=1.0)
    _setup_embedding(cache, embedding)

    mock_collection = MagicMock()
    mock_collection.document.return_value.set.side_effect = Exception("Write failed")
    cache._mock_db.collection.return_value = mock_collection

    with patch("google.cloud.firestore.SERVER_TIMESTAMP", "MOCK_SERVER_TIMESTAMP", create=True):
        # Should not raise
        cache.store("Hello", "World")


def test_store_handles_embedding_error_gracefully(cache):
    """If embedding call raises during store, no exception propagates."""
    cache._mock_genai.models.embed_content.side_effect = Exception("Embedding API error")

    # Should not raise
    cache.store("Hello", "World")


# ---------------------------------------------------------------------------
# _cosine_similarity() tests
# ---------------------------------------------------------------------------

def test_cosine_similarity_identical_vectors(cache):
    """Identical vectors should have cosine similarity of 1.0."""
    v = [1.0, 2.0, 3.0, 4.0]
    sim = cache._cosine_similarity(v, v)
    assert abs(sim - 1.0) < 1e-6


def test_cosine_similarity_orthogonal_vectors(cache):
    """Orthogonal vectors should have cosine similarity of 0.0."""
    v1 = [1.0, 0.0, 0.0]
    v2 = [0.0, 1.0, 0.0]
    sim = cache._cosine_similarity(v1, v2)
    assert abs(sim) < 1e-6


def test_cosine_similarity_zero_vector_returns_zero(cache):
    """A zero vector should return 0.0, not raise."""
    v1 = [0.0, 0.0, 0.0]
    v2 = [1.0, 2.0, 3.0]
    sim = cache._cosine_similarity(v1, v2)
    assert sim == 0.0
