"""
rag_types.py
The answer types shared by the full RAG pipeline and the light label lookup.

No LangChain or ChromaDB import here, so medicue_entry.py can answer from stored labels
on a server that has neither.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from langchain_core.documents import Document

ANSWERED = "answered"
NOT_FOUND = "not_found"
UNSUPPORTED_DRUG = "unsupported_drug"
SECTION_MISSING = "section_missing"
SAFETY_REFUSAL = "safety_refusal"


@dataclass
class Source:
    drug: str
    section: str
    url: str
    label_type: str = ""
    relevance: float = 0.0

    @property
    def title(self) -> str:
        return f"{self.drug.title()} - {self.section}"


@dataclass
class RAGResponse:
    answer: str
    status: str
    sources: list[Source] = field(default_factory=list)
    drugs: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    retrieved: list[tuple[Document, float]] = field(default_factory=list)
    preview: str | None = None
