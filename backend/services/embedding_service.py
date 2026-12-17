"""
NexusAI — Embedding Service
Generates embeddings via the provider selected by EMBEDDING_PROVIDER:
  - "ollama" (default): local Ollama, nomic-embed-text (768 dimensions)
  - "gemini": Gemini embeddings API (free tier), text-embedding-004 by default,
    for cloud demos where Ollama cannot run. Requires GEMINI_API_KEY.

Note: vectors from different providers/models are not interchangeable. Use a
fresh Chroma collection (or CHROMA_PERSIST_DIR) when switching providers —
the free-tier demo does this automatically via an ephemeral /tmp directory.
"""

import hashlib
import logging
from typing import Dict, List, Optional

import httpx
import ollama as ollama_client

from config import settings

logger = logging.getLogger("nexusai.embeddings")

GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta/models"


class EmbeddingService:
    """Embedding generation (Ollama or Gemini) with in-memory caching."""

    def __init__(self):
        self.provider = (settings.embedding_provider or "ollama").strip().lower()
        if self.provider == "gemini":
            self.model = settings.gemini_embedding_model
        else:
            self.model = settings.embedding_model
        self._cache: Dict[str, List[float]] = {}
        # Default until the first real embedding tells us the true dimension
        # (both nomic-embed-text and text-embedding-004 are 768-dim).
        self.embedding_dimension = 768

    # ------------------------------------------------------------------ API
    def generate_embedding(self, text: str) -> List[float]:
        """Generate an embedding for a single text string."""
        cache_key = self._make_cache_key(text)
        if cache_key in self._cache:
            return self._cache[cache_key]

        cleaned_text = text.replace("\n", " ").strip()
        if not cleaned_text:
            return [0.0] * self.embedding_dimension

        embeddings = self._embed_batch([cleaned_text])
        embedding = embeddings[0]
        self._cache[cache_key] = embedding
        return embedding

    def generate_embeddings(self, texts: List[str], batch_size: int = 50) -> List[List[float]]:
        """Generate embeddings for multiple texts, preserving input order."""
        if not texts:
            return []

        all_embeddings: List[Optional[List[float]]] = [None] * len(texts)
        uncached_indices = []
        uncached_texts = []

        for i, text in enumerate(texts):
            cache_key = self._make_cache_key(text)
            if cache_key in self._cache:
                all_embeddings[i] = self._cache[cache_key]
            else:
                uncached_indices.append(i)
                uncached_texts.append(text.replace("\n", " ").strip() or "empty")

        if uncached_texts:
            logger.info(
                f"🔄 Generating embeddings for {len(uncached_texts)} texts "
                f"({len(texts) - len(uncached_texts)} cached) using {self.provider}/{self.model}"
            )
            for batch_start in range(0, len(uncached_texts), batch_size):
                batch = uncached_texts[batch_start : batch_start + batch_size]
                embeddings = self._embed_batch(batch)
                for j, embedding in enumerate(embeddings):
                    global_idx = uncached_indices[batch_start + j]
                    all_embeddings[global_idx] = embedding
                    self._cache[self._make_cache_key(texts[global_idx])] = embedding
                logger.info(
                    f"✅ Batch {batch_start // batch_size + 1}: embedded {len(batch)} texts"
                )

        return [
            emb if emb is not None else [0.0] * self.embedding_dimension
            for emb in all_embeddings
        ]

    def clear_cache(self) -> int:
        """Clear the embedding cache. Returns the number of entries cleared."""
        count = len(self._cache)
        self._cache.clear()
        logger.info(f"🧹 Embedding cache cleared ({count} entries)")
        return count

    def _local_embedding(self, text: str) -> List[float]:
        import math, re
        vec=[0.0]*768
        for tok in re.findall(r"[a-z0-9]+", text.lower()):
            h=int(hashlib.md5(tok.encode()).hexdigest(),16)
            vec[h%768]+=1.0
            vec[(h//768)%768]+=0.5
        norm=math.sqrt(sum(v*v for v in vec)) or 1.0
        return [v/norm for v in vec]

    # ------------------------------------------------------------- providers
    def _embed_batch(self, texts: List[str]) -> List[List[float]]:
        try:
            if self.provider == "ollama":
                embeddings = self._embed_ollama(texts)
            elif self.provider == "gemini":
                embeddings = self._embed_gemini(texts)
            else:
                raise RuntimeError(
                    f"Unknown EMBEDDING_PROVIDER '{self.provider}'. Use 'ollama' or 'gemini'."
                )
        except Exception as e:
            # Cloud demo fallback: provider unreachable / key missing must not
            # break the product. Use deterministic local hashing embeddings
            # (bag-of-words, 768-dim) so upload/search/chat keep working.
            logger.warning(f"Embedding provider {self.provider} unavailable ({e}); using local fallback embeddings")
            embeddings = [self._local_embedding(t) for t in texts]

        if embeddings and embeddings[0]:
            # Track the real dimension instead of assuming 768.
            self.embedding_dimension = len(embeddings[0])
        return embeddings

    def _embed_ollama(self, texts: List[str]) -> List[List[float]]:
        response = ollama_client.embed(model=self.model, input=texts)
        return [list(e) for e in response["embeddings"]]

    def _embed_gemini(self, texts: List[str]) -> List[List[float]]:
        if not settings.gemini_api_key:
            raise RuntimeError(
                "EMBEDDING_PROVIDER=gemini but GEMINI_API_KEY is not set. "
                "Create a free key at https://aistudio.google.com/apikey and set "
                "GEMINI_API_KEY in the environment (never hardcode it)."
            )
        headers = {
            "x-goog-api-key": settings.gemini_api_key,
            "Content-Type": "application/json",
        }
        model_path = f"models/{self.model}"
        with httpx.Client(timeout=60.0) as client:
            if len(texts) == 1:
                resp = client.post(
                    f"{GEMINI_API_BASE}/{self.model}:embedContent",
                    headers=headers,
                    json={
                        "model": model_path,
                        "content": {"parts": [{"text": texts[0]}]},
                    },
                )
                resp.raise_for_status()
                return [list(resp.json()["embedding"]["values"])]

            resp = client.post(
                f"{GEMINI_API_BASE}/{self.model}:batchEmbedContents",
                headers=headers,
                json={
                    "requests": [
                        {
                            "model": model_path,
                            "content": {"parts": [{"text": t}]},
                        }
                        for t in texts
                    ]
                },
            )
            resp.raise_for_status()
            return [list(e["values"]) for e in resp.json()["embeddings"]]

    def _make_cache_key(self, text: str) -> str:
        """Cache key scoped to provider+model so vectors never mix across providers."""
        normalized = f"{self.provider}:{self.model}:{text.strip().lower()}"
        return hashlib.md5(normalized.encode("utf-8")).hexdigest()
