"""
NexusAI — Configuration Management
Loads settings from environment variables with validation.

Providers are env-driven so the same code runs fully locally (Ollama) or on a
free-tier cloud demo (Groq for chat + Gemini for embeddings):

    LLM_PROVIDER=ollama|groq          (default: ollama)
    EMBEDDING_PROVIDER=ollama|gemini  (default: ollama)

API keys are read from the environment only — never hardcode them.
"""

from typing import List, Optional
from pydantic_settings import BaseSettings
from pydantic import Field


class Settings(BaseSettings):
    """Application settings loaded from environment variables."""

    # LLM provider: "ollama" (local, default) or "groq" (free-tier cloud demo)
    llm_provider: str = Field(default="ollama", env="LLM_PROVIDER")
    groq_api_key: Optional[str] = Field(default=None, env="GROQ_API_KEY")

    # Embedding provider: "ollama" (local, default) or "gemini" (free-tier cloud demo)
    embedding_provider: str = Field(default="ollama", env="EMBEDDING_PROVIDER")
    gemini_api_key: Optional[str] = Field(default=None, env="GEMINI_API_KEY")
    gemini_embedding_model: str = Field(
        default="text-embedding-004", env="GEMINI_EMBEDDING_MODEL"
    )

    # Ollama (Free, local LLM) + model names.
    # For Groq set LLM_MODEL to a current Groq model, e.g. openai/gpt-oss-120b
    # (llama-3.3-70b-versatile was retired 2026-08-16 and is auto-remapped).
    ollama_base_url: str = Field(default="http://localhost:11434", env="OLLAMA_BASE_URL")
    llm_model: str = Field(default="llama3", env="LLM_MODEL")
    embedding_model: str = Field(default="nomic-embed-text", env="EMBEDDING_MODEL")

    # ChromaDB (Free, local vector DB)
    chroma_persist_dir: str = Field(default="./chroma_data", env="CHROMA_PERSIST_DIR")
    chroma_collection_name: str = Field(default="nexusai_documents", env="CHROMA_COLLECTION_NAME")

    # Database
    database_url: str = Field(
        default="postgresql://nexusai:nexusai_secret@localhost:5432/nexusai_db",
        env="DATABASE_URL",
    )

    # Redis (legacy config only — ingestion is synchronous; not used at runtime)
    redis_url: str = Field(default="redis://localhost:6379/0", env="REDIS_URL")

    # App
    app_env: str = Field(default="development", env="APP_ENV")
    app_debug: bool = Field(default=True, env="APP_DEBUG")
    # Render (and most PaaS) inject PORT; the uvicorn start command also uses $PORT.
    port: int = Field(default=8000, env="PORT")
    cors_origins: str = Field(
        default="http://localhost:3000,http://127.0.0.1:3000",
        env="CORS_ORIGINS",
    )
    upload_dir: str = Field(default="./uploads", env="UPLOAD_DIR")
    max_file_size_mb: int = Field(default=50, env="MAX_FILE_SIZE_MB")

    # Seed one sample document on startup (demo mode). Only seeds when the
    # documents table is empty; failures are logged, never fatal.
    seed_sample_doc: bool = Field(default=True, env="SEED_SAMPLE_DOC")

    # Chunking
    chunk_size: int = Field(default=512, env="CHUNK_SIZE")
    chunk_overlap: int = Field(default=50, env="CHUNK_OVERLAP")

    # LLM Settings
    max_context_tokens: int = Field(default=3000, env="MAX_CONTEXT_TOKENS")
    temperature: float = Field(default=0.1, env="TEMPERATURE")

    @property
    def cors_origins_list(self) -> List[str]:
        origins = [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]
        # Always allow Amna's own hosted frontends (Vercel + GitHub Pages copy).
        for own in (
            "https://nexusai-seven-peach.vercel.app",
            "https://amnakhan1323.github.io",
        ):
            if own not in origins:
                origins.append(own)
        return origins

    class Config:
        env_file = ".env"
        env_file_encoding = "utf-8"
        case_sensitive = False


settings = Settings()
