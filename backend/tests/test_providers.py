"""
NexusAI — Provider swap tests (Ollama local vs Groq/Gemini free-tier demo).
All network calls are mocked; no API keys or Ollama needed.
"""

from unittest.mock import MagicMock, patch

import pytest

from config import settings
from services.embedding_service import EmbeddingService
from services.rag_service import RAGService


def _rag_service(provider, model="llama3"):
    with patch.object(settings, "llm_provider", provider), \
         patch.object(settings, "llm_model", model), \
         patch("services.rag_service.EmbeddingService"), \
         patch("services.rag_service.VectorStoreService"):
        return RAGService()


def _mock_httpx_client(mock_client_cls, payload):
    response = MagicMock()
    response.status_code = 200
    response.json.return_value = payload
    response.raise_for_status.return_value = None
    client = mock_client_cls.return_value.__enter__.return_value
    client.post.return_value = response
    return client


class TestGroqProvider:
    def test_groq_missing_key_is_clear_error(self):
        service = _rag_service("groq")
        with patch.object(settings, "groq_api_key", None):
            with pytest.raises(RuntimeError, match="GROQ_API_KEY is not set"):
                service._call_llm("hello")

    def test_groq_falls_back_to_free_model(self):
        # "llama3" is the Ollama default, not a Groq model id.
        assert _rag_service("groq").model == "openai/gpt-oss-120b"
        assert _rag_service("groq", model="openai/gpt-oss-20b").model == "openai/gpt-oss-20b"
        assert _rag_service("ollama").model == "llama3"

    def test_groq_retired_models_are_remapped(self):
        # Retired 2026-08-16 for free/developer tiers; a stale LLM_MODEL env
        # var on the host must not break chat (extractive fallback, 0 tokens).
        assert _rag_service("groq", model="llama-3.3-70b-versatile").model == "openai/gpt-oss-120b"
        assert _rag_service("groq", model="llama-3.1-8b-instant").model == "openai/gpt-oss-20b"

    def test_groq_call_shape(self):
        service = _rag_service("groq")
        payload = {
            "choices": [{"message": {"content": "Answer [Source 1]."}}],
            "usage": {"total_tokens": 42},
        }
        with patch.object(settings, "groq_api_key", "test-key"), \
             patch("services.rag_service.httpx.Client") as mock_client_cls:
            client = _mock_httpx_client(mock_client_cls, payload)
            answer, tokens = service._call_llm("What is NexusAI?")

        assert answer == "Answer [Source 1]."
        assert tokens == 42
        url = client.post.call_args.args[0]
        kwargs = client.post.call_args.kwargs
        assert url == "https://api.groq.com/openai/v1/chat/completions"
        assert kwargs["headers"]["Authorization"] == "Bearer test-key"
        assert kwargs["json"]["model"] == "openai/gpt-oss-120b"
        assert kwargs["json"]["messages"][0]["role"] == "system"

    def test_groq_http_error_includes_status_and_body(self):
        service = _rag_service("groq", model="llama-3.3-70b-versatile")
        with patch.object(settings, "groq_api_key", "test-key"), \
             patch("services.rag_service.httpx.Client") as mock_client_cls:
            client = _mock_httpx_client(mock_client_cls, {})
            response = client.post.return_value
            response.status_code = 400
            response.text = '{"error":{"code":"model_decommissioned"}}'
            with pytest.raises(RuntimeError, match="model_decommissioned"):
                service._call_llm("hello")
        # Retired model was remapped before the call, so this is a safety net.
        assert client.post.call_args.kwargs["json"]["model"] == "openai/gpt-oss-120b"

    def test_unknown_provider_is_clear_error(self):
        service = _rag_service("bogus")
        with pytest.raises(RuntimeError, match="Unknown LLM_PROVIDER"):
            service._call_llm("hello")


class TestGeminiEmbeddings:
    def _embedding_service(self, provider):
        with patch.object(settings, "embedding_provider", provider):
            return EmbeddingService()

    def test_gemini_missing_key_falls_back_to_local_embedding(self):
        # Demo must not break when the key is missing: deterministic local
        # hashing embedding (768-dim) instead of an exception.
        service = self._embedding_service("gemini")
        with patch.object(settings, "gemini_api_key", None):
            embedding = service.generate_embedding("hello")
        assert len(embedding) == 768
        assert any(v != 0.0 for v in embedding)

    def test_gemini_single_embedding_and_dimension(self):
        service = self._embedding_service("gemini")
        payload = {"embedding": {"values": [0.1, 0.2, 0.3]}}
        with patch.object(settings, "gemini_api_key", "test-key"), \
             patch("services.embedding_service.httpx.Client") as mock_client_cls:
            client = _mock_httpx_client(mock_client_cls, payload)
            embedding = service.generate_embedding("hello")

        assert embedding == [0.1, 0.2, 0.3]
        # Dimension is learned from the response, not hardcoded.
        assert service.embedding_dimension == 3
        url = client.post.call_args.args[0]
        kwargs = client.post.call_args.kwargs
        assert url.endswith("models/text-embedding-004:embedContent")
        assert kwargs["headers"]["x-goog-api-key"] == "test-key"
        assert "test-key" not in url  # key never travels in the URL

    def test_gemini_batch_embeddings(self):
        service = self._embedding_service("gemini")
        payload = {"embeddings": [{"values": [1.0]}, {"values": [2.0]}]}
        with patch.object(settings, "gemini_api_key", "test-key"), \
             patch("services.embedding_service.httpx.Client") as mock_client_cls:
            client = _mock_httpx_client(mock_client_cls, payload)
            embeddings = service.generate_embeddings(["a", "b"])

        assert embeddings == [[1.0], [2.0]]
        assert client.post.call_args.args[0].endswith(":batchEmbedContents")

    def test_unknown_provider_falls_back_to_local_embedding(self):
        service = self._embedding_service("bogus")
        embedding = service.generate_embedding("hello")
        assert len(embedding) == 768
