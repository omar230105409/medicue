"""Source-backed retrieval facade. Llama extracts intent only; never writes medical claims."""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass, field

import config
from drug_catalog import DrugCatalog
from errors import EmptyKnowledgeBaseError, InvalidQuestionError
from langchain_core.documents import Document
from langchain_core.language_models import BaseChatModel
from llm_services import collection_count, get_llm, open_vector_store, translate_ollama_exception
from safety import check_safety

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


def validate_question(question: str) -> str:
    """Clean the input or raise InvalidQuestionError."""
    q = (question or "").strip()
    if not q:
        raise InvalidQuestionError("Please type a question.")
    if len(q) > config.MAX_QUESTION_CHARS:
        raise InvalidQuestionError(
            f"Your question is too long ({len(q)} characters). "
            f"Please keep it under {config.MAX_QUESTION_CHARS} characters."
        )
    if not re.search(r"[^\W\d_]", q):  # no letters at all
        raise InvalidQuestionError("Please ask a question in words, e.g. 'What is metformin used for?'")
    return q


class RAGPipeline:
    def __init__(
        self,
        store=None,
        llm: BaseChatModel | None = None,
        catalog: DrugCatalog | None = None,
        top_k=config.TOP_K,
        threshold=config.RELEVANCE_THRESHOLD,
        filtered_threshold=config.FILTERED_RELEVANCE_THRESHOLD,
    ):
        self.store = store if store is not None else open_vector_store()
        if collection_count(self.store) == 0:
            raise EmptyKnowledgeBaseError(
                "The medical knowledge base is empty.", fix="python ingest_drugs.py"
            )
        self.catalog = catalog or DrugCatalog.from_store(self.store)
        self.llm = llm if llm is not None else get_llm()
        self.top_k, self.threshold, self.filtered_threshold = top_k, threshold, filtered_threshold
        # One shared pipeline can be used by multiple authenticated sessions.
        self._answer_lock = threading.RLock()

    def answer(
        self, question: str, restrict_to: list[str] | None = None, *, allow_dynamic: bool = True
    ) -> RAGResponse:
        from smart_answers import general_answer

        q = validate_question(question)
        safety = check_safety(q)
        if safety:
            return RAGResponse(safety.message, SAFETY_REFUSAL)
        with self._answer_lock:
            return general_answer(self, q, restrict_to=restrict_to, allow_dynamic=allow_dynamic)

    def retrieve(
        self, search_q: str, drug: str | None = None, fields: list[str] | None = None, k: int | None = None
    ) -> list[tuple[Document, float]]:
        """Similarity search, optionally restricted to one drug and some sections."""
        conditions = []
        if drug:
            conditions.append({"drug": {"$eq": drug}})
        if fields:
            conditions.append({"section_field": {"$in": list(fields)}})
        where = None if not conditions else conditions[0] if len(conditions) == 1 else {"$and": conditions}
        try:  # embedding the question calls Ollama, which can fail like generation can
            return self.store.similarity_search_with_relevance_scores(
                search_q, k=k or self.top_k, filter=where
            )
        except Exception as exc:
            raise translate_ollama_exception(exc) from exc
