"""
NexusAI — Document Intelligence Platform
FastAPI Application Entry Point
"""

import asyncio
import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from config import settings
from database.connection import engine, Base
from routers import documents, chat

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("nexusai")


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Startup and shutdown events."""
    logger.info("🚀 Starting NexusAI Backend...")
    Base.metadata.create_all(bind=engine)
    os.makedirs(settings.upload_dir, exist_ok=True)
    logger.info("✅ Database tables created")
    logger.info(f"📂 Upload directory: {settings.upload_dir}")
    from services.rag_service import resolve_llm_config

    llm_provider, llm_model = resolve_llm_config()
    logger.info(
        f"🤖 Providers: LLM={llm_provider} ({llm_model}), "
        f"embeddings={settings.embedding_provider}"
    )
    if settings.seed_sample_doc:
        # Demo mode: seed one sample doc so Q&A works immediately.
        # Failures (e.g. missing API key) are logged, never fatal.
        try:
            from services.sample_seed import seed_sample_document

            await asyncio.to_thread(seed_sample_document)
        except Exception as e:
            logger.warning(f"⚠️ Sample document seeding failed (continuing): {e}")
    yield
    logger.info("🛑 Shutting down NexusAI Backend...")


app = FastAPI(
    title="NexusAI — Document Intelligence Platform",
    description="AI-powered document Q&A with RAG architecture, citation tracking, and semantic search.",
    version="1.0.0",
    docs_url="/docs",
    redoc_url="/redoc",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(documents.router, prefix="/api/documents", tags=["Documents"])
app.include_router(chat.router, prefix="/api/chat", tags=["Chat"])


@app.get("/", tags=["Health"])
async def root():
    return {
        "name": "NexusAI — Document Intelligence Platform",
        "version": "1.0.0",
        "status": "operational",
        "docs": "/docs",
    }


@app.get("/health", tags=["Health"])
async def health_check():
    # Report the effective LLM config (after retired-model remapping) so a
    # stale LLM_MODEL on the host is visible without reading logs. No secrets:
    # only whether a key is configured, never its value.
    from services.rag_service import resolve_llm_config

    llm_provider, llm_model = resolve_llm_config()
    return {
        "status": "healthy",
        "service": "nexusai-backend",
        "llm_provider": llm_provider,
        "llm_model": llm_model,
        "llm_configured": bool(settings.groq_api_key) if llm_provider == "groq" else True,
        "embedding_provider": settings.embedding_provider,
    }


if __name__ == "__main__":
    import uvicorn

    # PORT is injected by Render/most PaaS; defaults to 8000 locally.
    uvicorn.run(app, host="0.0.0.0", port=settings.port)
