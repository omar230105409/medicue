"""Test doubles shared by the offline tests (no Ollama, no internet)."""

from __future__ import annotations

import math
import re
import zlib

from langchain_core.embeddings import Embeddings
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from pydantic import Field

_STOPWORDS = {
    "the",
    "a",
    "an",
    "of",
    "is",
    "are",
    "what",
    "for",
    "to",
    "in",
    "and",
    "or",
    "on",
    "with",
    "be",
    "by",
    "it",
    "this",
    "that",
    "drug",
    "section",
    "label",
    "do",
    "does",
    "i",
    "me",
    "my",
}


class KeywordEmbeddings(Embeddings):
    """Bag-of-words hashed embedding: texts sharing words are similar.

    Deterministic and meaningful enough to test filtering, thresholds and
    "unrelated question" behaviour without a real embedding model.
    """

    def __init__(self, dim: int = 512):
        self.dim = dim

    def _embed(self, text: str) -> list[float]:
        vec = [0.0] * self.dim
        for word in re.findall(r"[a-z]+", text.lower()):
            if word in _STOPWORDS:
                continue
            vec[zlib.crc32(word.encode()) % self.dim] += 1.0
        vec[-1] += 0.01  # never a zero vector
        norm = math.sqrt(sum(v * v for v in vec))
        return [v / norm for v in vec]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._embed(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._embed(text)


class RecordingChatModel(BaseChatModel):
    """Chat model that records every prompt and returns queued replies (or raises)."""

    responses: list[str] = Field(default_factory=list)
    default: str = "Based on the label excerpts: - grounded answer [1]"
    error: Exception | None = None
    calls: list[str] = Field(default_factory=list)

    def _generate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:
        self.calls.append("\n".join(str(m.content) for m in messages))
        if self.error is not None:
            raise self.error
        text = self.responses.pop(0) if self.responses else self.default
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content=text))])

    @property
    def _llm_type(self) -> str:
        return "recording-fake"
