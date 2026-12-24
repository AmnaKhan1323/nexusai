"""
NexusAI — RAG Service
Full Retrieval-Augmented Generation pipeline:
Query → Embed → Search ChromaDB → Context → LLM → Citations

LLM provider is env-driven (LLM_PROVIDER):
  - "ollama" (default): local Ollama, fully free/offline
  - "groq": Groq free-tier API (OpenAI-compatible) for cloud demos where
    Ollama cannot run. Requires GROQ_API_KEY; set LLM_MODEL to a current Groq
    model such as openai/gpt-oss-120b. Retired Groq model ids left over in
    old deployments' env vars are remapped automatically (see
    RETIRED_GROQ_MODELS) so a stale LLM_MODEL cannot silently break chat.
"""

import logging
import re
from typing import Any, Dict, Iterable, List

import httpx
import ollama as ollama_client

from config import settings
from services.embedding_service import EmbeddingService
from services.vector_store import VectorStoreService
from utils.helpers import count_tokens, truncate_text

logger = logging.getLogger("nexusai.rag")

# Current default Groq chat model. llama-3.3-70b-versatile was shut down for
# free/developer tiers on 2026-08-16; Groq's recommended replacement is
# openai/gpt-oss-120b (https://console.groq.com/docs/deprecations).
DEFAULT_GROQ_MODEL = "openai/gpt-oss-120b"

# Retired / non-Groq model ids -> current replacement. Applied whenever the
# provider is Groq, so an old LLM_MODEL env var on the host (e.g. Render)
# keeps working after a model retirement instead of failing every chat call
# and silently degrading to extractive answers with tokens_used=0.
RETIRED_GROQ_MODELS = {
    "llama-3.3-70b-versatile": "openai/gpt-oss-120b",
    "llama-3.1-8b-instant": "openai/gpt-oss-20b",
    # Ollama defaults are not Groq model ids.
    "llama3": DEFAULT_GROQ_MODEL,
    "llama3:latest": DEFAULT_GROQ_MODEL,
    "": DEFAULT_GROQ_MODEL,
}


def resolve_llm_config(provider=None, model=None):
    """Resolve the effective (provider, model) from settings/env values.

    Mirrors RAGService's rules without constructing services, so startup
    logs and /health report the model that will actually be called:
    - provider "ollama" with a Groq key present auto-switches to Groq
      (free-tier demo hosts set the key but may not set LLM_PROVIDER);
    - retired Groq model ids are remapped to their replacements.
    """
    provider = (provider if provider is not None else settings.llm_provider) or "ollama"
    provider = provider.strip().lower()
    if provider == "ollama" and getattr(settings, "groq_api_key", None):
        provider = "groq"
    model = (model if model is not None else settings.llm_model) or ""
    model = model.strip()
    if provider == "groq":
        model = RETIRED_GROQ_MODELS.get(model, model)
    return provider, model

_LEXICAL_STOP_WORDS = {
    "what", "is", "the", "a", "an", "how", "does", "do", "in", "of", "to",
    "and", "or", "for", "on", "with", "about", "tell", "me", "explain",
    "please", "who", "when", "where", "why", "which", "are", "was", "were",
    "it", "this", "that", "would", "could", "should", "can", "will",
    "shall", "may", "might", "must",
}
_TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)


def _normalize_token(token: str) -> str:
    """Light normalization so simple inflections still match as whole tokens.

    This intentionally does not do substring/prefix matching: e.g. the
    question token "mars" must not match the unrelated context token
    "smart" merely because one is contained in the other.
    """
    token = token.lower()
    if len(token) > 4 and token.endswith("ies"):
        token = token[:-3] + "y"
    elif len(token) > 4 and token.endswith(("ches", "shes", "sses", "xes", "zes")):
        token = token[:-2]
    elif len(token) > 3 and token.endswith("s") and not token.endswith(("ss", "us", "is")):
        token = token[:-1]

    if len(token) > 6 and token.endswith("ing"):
        token = token[:-3]
    elif len(token) > 5 and token.endswith("ed"):
        token = token[:-2]
    return token


def _meaningful_tokens(text: str) -> set:
    return {
        _normalize_token(token)
        for token in _TOKEN_RE.findall(text or "")
        if len(token) > 2 and token.lower() not in _LEXICAL_STOP_WORDS
    }


def has_lexical_overlap(question: str, contents: Iterable[str]) -> bool:
    """Return True only when a meaningful question token appears as a token.

    Word-boundary/token matching prevents false positives from substrings
    (for example, "mars" inside "smart" or "colony" inside another word).
    Longer questions need at least two meaningful token matches, so one
    generic shared word (for example, "work" in both "How would a Mars
    colony work?" and "How does NexusAI work?") cannot pass the gate alone.
    """
    question_tokens = _meaningful_tokens(question)
    if not question_tokens:
        return True
    context_tokens = set()
    for content in contents:
        context_tokens.update(_meaningful_tokens(content))
    required_matches = 1 if len(question_tokens) <= 2 else 2
    return len(question_tokens & context_tokens) >= required_matches


SYSTEM_PROMPT = """You are NexusAI, an advanced document intelligence assistant. Your role is to provide accurate, well-structured answers based ONLY on the provided document context.

INSTRUCTIONS:
1. Answer the user's question using ONLY the information from the provided context chunks.
2. If the context does not contain enough information to fully answer the question, clearly state what information is available and what is missing.
3. NEVER fabricate or hallucinate information not present in the context.
4. When referencing information, cite the source using [Source N] notation, where N corresponds to the chunk number.
5. Structure your answers clearly with paragraphs, bullet points, or numbered lists as appropriate.
6. Be concise but thorough — provide complete answers without unnecessary verbosity.
7. If multiple sources provide related information, synthesize them into a coherent answer.

FORMATTING:
- Use Markdown formatting for readability.
- Use **bold** for key terms and important points.
- Use bullet points for lists of items.
- Include [Source N] citations inline where you reference specific information.
"""


class RAGService:
    """Orchestrates the full RAG pipeline for question answering."""

    def __init__(self):
        self.embedding_service = EmbeddingService()
        self.vector_store = VectorStoreService()
        configured_model = (settings.llm_model or "").strip()
        self.provider, self.model = resolve_llm_config()
        if self.provider == "groq" and self.model != configured_model:
            logger.warning(
                f"LLM_MODEL={configured_model!r} is retired/not a Groq model; "
                f"using {self.model!r} instead. Update LLM_MODEL on the host."
            )
        self.max_context_tokens = settings.max_context_tokens
        self.temperature = settings.temperature

    def generate_answer(
        self,
        question: str,
        top_k: int = 5,
        score_threshold: float = 0.3,
    ) -> Dict[str, Any]:
        """Execute the full RAG pipeline.

        Args:
            question: The user's natural language question.
            top_k: Number of relevant chunks to retrieve.
            score_threshold: Minimum relevance score for retrieved chunks.

        Returns:
            Dict with keys: answer, citations, tokens_used.
        """
        logger.info(f"🔄 RAG Pipeline started for: '{question[:80]}...'")

        # Step 1: Embed the query
        query_embedding = self.embedding_service.generate_embedding(question)
        logger.info(f"✅ Query embedded via {self.embedding_service.provider}")

        # Step 2: Search ChromaDB for relevant chunks
        search_results = self.vector_store.search(
            query_vector=query_embedding,
            top_k=top_k,
            score_threshold=score_threshold,
        )

        # Lexical relevance gate: hash-embedding similarity alone lets
        # unrelated questions through with irrelevant citations. Require at
        # least one meaningful question token to appear as a whole token in
        # retrieved chunks (never as a substring of an unrelated word).
        if not has_lexical_overlap(
            question,
            ((r.get("metadata") or {}).get("content", "") for r in search_results),
        ):
            search_results = []
        if not search_results:
            logger.warning("No relevant documents found")
            return {
                "answer": (
                    "I couldn't find any relevant information in the uploaded documents "
                    "to answer your question. Please make sure you've uploaded documents "
                    "related to your query, or try rephrasing your question."
                ),
                "citations": [],
                "tokens_used": 0,
            }

        # Step 3: Build context from retrieved chunks
        context_chunks = self._build_context(search_results)
        logger.info(f"📋 Context built from {len(context_chunks)} chunks")

        # Step 4: Format context and build prompt
        context_text = self._format_context(context_chunks)
        user_prompt = self._build_user_prompt(question, context_text)

        # Step 5: Call LLM (Ollama locally, Groq on the free-tier demo)
        try:
            answer, tokens_used = self._call_llm(user_prompt)
            logger.info(
                f"✅ {self.provider}/{self.model} response generated "
                f"({tokens_used} tokens)"
            )
        except Exception as e:
            # Never 500 for visitors: extractive answer from retrieved chunks.
            # Log loudly with provider/model: this path returns tokens_used=0
            # and must never look like a successful LLM answer in the logs.
            logger.error(
                f"❌ LLM call failed provider={self.provider} model={self.model}: {e} "
                f"— serving extractive fallback answer (tokens_used=0)"
            )
            parts=[f"Based on your documents: {c['content'][:600]} [Source {i+1}]" for i,c in enumerate(context_chunks[:3])]
            answer="\n\n".join(parts); tokens_used=0

        # Step 6: Extract citations
        citations = self._extract_citations(search_results, context_chunks)

        return {
            "answer": answer,
            "citations": citations,
            "tokens_used": tokens_used,
        }

    def _build_context(self, search_results: List[Dict]) -> List[Dict]:
        """Build context from search results, respecting token limits."""
        context_chunks = []
        total_tokens = 0

        for result in search_results:
            metadata = result.get("metadata", {})
            content = metadata.get("content", "")
            chunk_tokens = count_tokens(content)

            if total_tokens + chunk_tokens > self.max_context_tokens:
                remaining_budget = self.max_context_tokens - total_tokens
                if remaining_budget > 50:
                    content = truncate_text(content, remaining_budget)
                    chunk_tokens = count_tokens(content)
                else:
                    break

            context_chunks.append({
                "content": content,
                "document_name": metadata.get("document_name", "Unknown"),
                "document_id": metadata.get("document_id", ""),
                "chunk_index": metadata.get("chunk_index", 0),
                "score": result.get("score", 0.0),
                "token_count": chunk_tokens,
            })
            total_tokens += chunk_tokens

        return context_chunks

    def _format_context(self, chunks: List[Dict]) -> str:
        """Format context chunks into a structured text block for the prompt."""
        context_parts = []

        for i, chunk in enumerate(chunks):
            source_label = f"[Source {i + 1}] (from: {chunk['document_name']}, relevance: {chunk['score']:.2f})"
            context_parts.append(f"{source_label}\n{chunk['content']}")

        return "\n\n---\n\n".join(context_parts)

    def _build_user_prompt(self, question: str, context: str) -> str:
        """Construct the user prompt with context and question."""
        return (
            f"CONTEXT FROM DOCUMENTS:\n"
            f"{'=' * 50}\n"
            f"{context}\n"
            f"{'=' * 50}\n\n"
            f"USER QUESTION: {question}\n\n"
            f"Please provide a comprehensive answer based on the context above. "
            f"Include [Source N] citations for key facts."
        )

    def _call_llm(self, user_prompt: str) -> tuple:
        """Call the configured LLM provider with system + user prompts.

        Returns:
            Tuple of (answer_text, tokens_used).
        """
        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ]
        if self.provider == "groq":
            return self._call_groq(messages)
        if self.provider != "ollama":
            raise RuntimeError(
                f"Unknown LLM_PROVIDER '{self.provider}'. Use 'ollama' or 'groq'."
            )
        return self._call_ollama(messages)

    def _call_ollama(self, messages: List[Dict[str, str]]) -> tuple:
        try:
            response = ollama_client.chat(
                model=self.model,
                messages=messages,
                options={
                    "temperature": self.temperature,
                    "num_predict": 1500,
                    "top_p": 0.95,
                },
            )
            answer = response["message"]["content"].strip()
            tokens_used = (
                response.get("eval_count", 0)
                + response.get("prompt_eval_count", 0)
            )
            return answer, tokens_used
        except Exception as e:
            logger.error(f"❌ Ollama LLM call failed: {e}")
            raise RuntimeError(
                f"LLM generation failed: {e}. "
                f"Make sure Ollama is running (ollama serve) and model '{self.model}' is pulled (ollama pull {self.model})."
            )

    def _call_groq(self, messages: List[Dict[str, str]]) -> tuple:
        if not settings.groq_api_key:
            raise RuntimeError(
                "LLM generation failed: LLM_PROVIDER=groq but GROQ_API_KEY is not set. "
                "Create a free key at https://console.groq.com/keys and set "
                "GROQ_API_KEY in the environment (never hardcode it)."
            )
        try:
            with httpx.Client(timeout=60.0) as client:
                resp = client.post(
                    "https://api.groq.com/openai/v1/chat/completions",
                    headers={
                        "Authorization": f"Bearer {settings.groq_api_key}",
                        "Content-Type": "application/json",
                    },
                    json={
                        "model": self.model,
                        "messages": messages,
                        "temperature": self.temperature,
                        "max_tokens": 1500,
                        "top_p": 0.95,
                    },
                )
                if resp.status_code >= 400:
                    # Include Groq's error body (e.g. model_decommissioned)
                    # so the cause is visible in host logs; never log the key.
                    raise RuntimeError(
                        f"Groq API HTTP {resp.status_code} for model "
                        f"'{self.model}': {resp.text[:500]}"
                    )
                data = resp.json()
            answer = data["choices"][0]["message"]["content"].strip()
            tokens_used = (data.get("usage") or {}).get("total_tokens", 0)
            return answer, tokens_used
        except RuntimeError:
            raise
        except Exception as e:
            logger.error(f"❌ Groq LLM call failed (model={self.model}): {e}")
            raise RuntimeError(f"LLM generation failed: {e}")

    def _extract_citations(
        self,
        search_results: List[Dict],
        context_chunks: List[Dict],
    ) -> List[Dict]:
        """Build citation objects from the retrieved context chunks."""
        citations = []

        for i, chunk in enumerate(context_chunks):
            citations.append({
                "document_name": chunk["document_name"],
                "document_id": chunk["document_id"],
                "chunk_index": chunk["chunk_index"],
                "content": chunk["content"][:500],
                "relevance_score": round(chunk["score"], 4),
                "page_number": chunk.get("page_number"),
            })

        return citations
