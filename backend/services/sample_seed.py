"""
NexusAI — Sample document seeding for the free-tier demo.

Guarded by SEED_SAMPLE_DOC=true and only runs when the documents table is
empty, so Q&A works immediately on a fresh deploy (Render's free disk is
ephemeral, so this re-seeds after every restart/redeploy). Embedding uses
whatever EMBEDDING_PROVIDER is configured. Any failure is logged by the
caller and is never fatal to startup; nothing is committed to the database
until embedding + vector upsert have both succeeded, so a failed seed
(e.g. missing API key) simply retries on the next startup.
"""

import logging
import uuid

from config import settings

logger = logging.getLogger("nexusai.seed")

SAMPLE_FILENAME = "NexusAI Sample Guide.txt"
# Deterministic id: re-seeding upserts the same vectors instead of duplicating.
SAMPLE_DOC_ID = str(uuid.uuid5(uuid.NAMESPACE_URL, "nexusai-sample-document"))

SAMPLE_TEXT = """NexusAI Sample Guide

What is NexusAI?
NexusAI is a document intelligence platform built by Amna Khan. It lets you
upload PDF and DOCX documents and ask natural-language questions about them.
Every answer is grounded in the uploaded documents and includes citations
that point back to the exact source chunks used, so answers can be verified
instead of trusted blindly.

How does NexusAI work?
NexusAI uses Retrieval-Augmented Generation, also known as RAG. When a
document is uploaded, the backend extracts its text, splits it into
overlapping chunks, converts each chunk into a vector embedding, and stores
those vectors in ChromaDB. When you ask a question, the question is embedded
with the same model, the most semantically similar chunks are retrieved, and
those chunks are passed to a large language model as context. The model
answers using only that context and cites sources with [Source N] markers.

What is the technology stack?
The frontend is built with Next.js 14, React 18, TypeScript, and Tailwind
CSS. The backend is a FastAPI service written in Python, using SQLAlchemy
with PostgreSQL for document metadata and chat history, and ChromaDB as the
vector store. Locally, NexusAI runs entirely for free with Ollama: Llama 3
for chat and nomic-embed-text for embeddings. The hosted live demo swaps
those for free-tier APIs instead: Groq serves the chat model and Gemini
provides embeddings, selected purely through environment variables
(LLM_PROVIDER and EMBEDDING_PROVIDER) with no code changes.

Why citations?
Large language models can hallucinate. NexusAI reduces that risk by
restricting the model to retrieved document context, instructing it to say
when the context is insufficient, and attaching citation cards that show the
source document, chunk, relevance score, and the exact text used. That makes
every answer auditable.

What can you try in this demo?
This sample document was seeded automatically so the demo works immediately.
Try asking: "How does NexusAI work?", "What is the technology stack?", or
"Why does NexusAI use citations?". You can also upload your own PDF or DOCX
file on the Documents page and ask questions about it. Note that the demo
runs on free tiers, so the backend may take up to a minute to wake up after
being idle, and uploaded documents reset when the demo restarts.
"""


def seed_sample_document() -> bool:
    """Seed the sample document if enabled and no documents exist yet.

    Returns True if a document was seeded. Raises on failure — the caller
    (startup lifespan) logs and continues.
    """
    if not settings.seed_sample_doc:
        return False

    # Imported here so module import never needs a DB or API keys.
    from database.connection import SessionLocal
    from database.models import Document, DocumentChunk
    from services.chunking import ChunkingService
    from services.embedding_service import EmbeddingService
    from services.vector_store import VectorStoreService

    db = SessionLocal()
    try:
        sample_exists = db.query(Document).filter(Document.id == SAMPLE_DOC_ID).count() > 0
        # Render free disk is ephemeral: Chroma vectors vanish on restart while
        # Postgres rows persist. Always re-upsert sample vectors (idempotent,
        # deterministic ids) so demo Q&A survives restarts.

        # Smaller chunks than the upload default so demo citations are focused.
        chunks = ChunkingService(
            chunk_size=min(settings.chunk_size, 200),
            chunk_overlap=settings.chunk_overlap,
        ).chunk_text(SAMPLE_TEXT)
        embeddings = EmbeddingService().generate_embeddings(
            [c["content"] for c in chunks]
        )

        vectors = [
            {
                "id": f"{SAMPLE_DOC_ID}_{i}",
                "values": embedding,
                "metadata": {
                    "document_id": SAMPLE_DOC_ID,
                    "document_name": SAMPLE_FILENAME,
                    "chunk_index": i,
                    "content": chunk["content"][:1000],
                    "token_count": chunk["token_count"],
                },
            }
            for i, (chunk, embedding) in enumerate(zip(chunks, embeddings))
        ]
        VectorStoreService().upsert_vectors(vectors)

        if sample_exists:
            logger.info("🌱 Re-upserted sample vectors after restart")
            return True
        doc = Document(
            id=SAMPLE_DOC_ID,
            filename=SAMPLE_FILENAME,
            file_type="txt",
            file_size=len(SAMPLE_TEXT.encode("utf-8")),
            chunk_count=len(chunks),
            total_tokens=sum(c["token_count"] for c in chunks),
            status="ready",
        )
        db.add(doc)
        for i, chunk in enumerate(chunks):
            db.add(
                DocumentChunk(
                    id=str(uuid.uuid4()),
                    document_id=SAMPLE_DOC_ID,
                    chunk_index=i,
                    content=chunk["content"],
                    embedding_id=f"{SAMPLE_DOC_ID}_{i}",
                    token_count=chunk["token_count"],
                    page_number=chunk.get("page_number"),
                )
            )
        db.commit()
        logger.info(f"🌱 Seeded sample document ({len(chunks)} chunks)")
        return True
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
