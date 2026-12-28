"""
llm_services.py
Shared access to Ollama (LLM + embeddings) and the Chroma vector store.

Both the ingestion script and the RAG pipeline use these helpers, so the
embedding model, task prefixes and collection settings are always identical
at write time and at query time.
"""

from __future__ import annotations

import gc
from pathlib import Path

import chromadb
from chromadb.api.shared_system_client import SharedSystemClient
from langchain_chroma import Chroma
from langchain_core.embeddings import Embeddings
from langchain_ollama import ChatOllama, OllamaEmbeddings

import config
from health import list_ollama_models
from errors import (
    EmptyKnowledgeBaseError,
    MediAssistError,
    ModelNotFoundError,
    OllamaConnectionError,
)

# --------------------------------------------------------------------------- health checks


def check_ollama(required_models: list[str] | None = None,
                 base_url: str = config.OLLAMA_BASE_URL) -> None:
    """Verify Ollama is running and the required models are pulled."""
    required = required_models or [config.LLM_MODEL, config.EMBED_MODEL]
    available = list_ollama_models(base_url)
    missing = [m for m in required if m.split(":")[0] not in available]
    if missing:
        raise ModelNotFoundError(
            f"Required Ollama model(s) not installed: {', '.join(missing)}.",
            fix=" && ".join(f"ollama pull {m}" for m in missing),
        )


def translate_ollama_exception(exc: Exception) -> MediAssistError:
    """Map low-level errors raised while calling Ollama to friendly errors."""
    if isinstance(exc, MediAssistError):
        return exc
    text = str(exc).lower()
    if "not found" in text and ("model" in text or "pull" in text):
        return ModelNotFoundError(
            f"An Ollama model is missing: {exc}",
            fix=f"ollama pull {config.LLM_MODEL} && ollama pull {config.EMBED_MODEL}",
        )
    if "timed out" in text or "timeout" in text or isinstance(exc, TimeoutError):
        return OllamaConnectionError(
            "The AI model took too long to respond (it may still be loading, or be busy).",
            fix="Wait a moment and try again. The first answer after starting Ollama can be slow.",
        )
    connection_words = ("connect", "connection", "refused", "unreachable")
    if any(w in text for w in connection_words) or isinstance(exc, (ConnectionError, OSError)):
        return OllamaConnectionError(
            "Lost connection to Ollama while generating the answer.",
            fix="Make sure Ollama is running (`ollama serve`) and try again.",
        )
    return MediAssistError(f"Unexpected error from the AI model: {exc}")


# --------------------------------------------------------------------------- models


class PrefixedEmbeddings(Embeddings):
    """Wrap an embedding model and add nomic-embed-text task prefixes.

    nomic-embed-text expects "search_document: " on stored texts and
    "search_query: " on questions; without them retrieval quality drops.
    """

    def __init__(self, base: Embeddings,
                 document_prefix: str = config.EMBED_DOCUMENT_PREFIX,
                 query_prefix: str = config.EMBED_QUERY_PREFIX):
        self.base = base
        self.document_prefix = document_prefix
        self.query_prefix = query_prefix

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return self.base.embed_documents([self.document_prefix + t for t in texts])

    def embed_query(self, text: str) -> list[float]:
        return self.base.embed_query(self.query_prefix + text)


def get_embeddings() -> Embeddings:
    """The project's embedding model (nomic-embed-text via Ollama, with prefixes)."""
    return PrefixedEmbeddings(OllamaEmbeddings(model=config.EMBED_MODEL, base_url=config.OLLAMA_BASE_URL,
                                               keep_alive=config.OLLAMA_KEEP_ALIVE_SECONDS))


def get_llm(temperature: float = config.LLM_TEMPERATURE) -> ChatOllama:
    """The project's chat model (llama3.2 via Ollama)."""
    return ChatOllama(
        model=config.LLM_MODEL,
        base_url=config.OLLAMA_BASE_URL,
        temperature=temperature,
        keep_alive=config.OLLAMA_KEEP_ALIVE_SECONDS,
        client_kwargs={"timeout": config.LLM_TIMEOUT_SECONDS},
    )


# --------------------------------------------------------------------------- vector store


def _cosine_relevance(distance: float) -> float:
    """Chroma cosine distance (0 = identical, 2 = opposite) -> relevance in [0, 1]."""
    return max(0.0, min(1.0, 1.0 - distance))


def open_vector_store(db_dir: Path | str = config.DB_DIR,
                      embeddings: Embeddings | None = None,
                      collection_name: str = config.COLLECTION_NAME,
                      create: bool = False) -> Chroma:
    """Open the persistent Chroma collection.

    create=False (query time): raise EmptyKnowledgeBaseError if it does not exist.
    create=True  (ingestion): create an empty cosine-distance collection.
    """
    db_dir = Path(db_dir)
    if not create and not (db_dir / "chroma.sqlite3").exists():
        raise EmptyKnowledgeBaseError(
            "The medical knowledge base has not been built yet.",
            fix="python ingest_drugs.py",
        )
    client = chromadb.PersistentClient(path=str(db_dir))
    if not create:
        existing = {c.name if hasattr(c, "name") else str(c) for c in client.list_collections()}
        if collection_name not in existing:
            raise EmptyKnowledgeBaseError(
                f"The knowledge base has no '{collection_name}' collection.",
                fix="python ingest_drugs.py",
            )
    return Chroma(
        client=client,
        collection_name=collection_name,
        embedding_function=embeddings if embeddings is not None else get_embeddings(),
        collection_configuration={"hnsw": {"space": "cosine"}} if create else None,
        relevance_score_fn=_cosine_relevance,
    )


def collection_count(store: Chroma) -> int:
    """Number of chunks stored in the collection."""
    return store._collection.count()


def release_vector_stores() -> None:
    """Drop Chroma's cached clients so the database folder can be moved/deleted.

    Needed on Windows, where open SQLite/HNSW handles block renaming the folder.
    clear_system_cache() alone only forgets the clients, so stop them first.
    """
    for system in list(SharedSystemClient._identifier_to_system.values()):
        try:
            system.stop()
        except Exception:  # a system that is already stopped is fine
            pass
    SharedSystemClient.clear_system_cache()
    gc.collect()
