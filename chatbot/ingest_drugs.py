"""
ingest_drugs.py
Build the MediAssist medical knowledge base from OpenFDA drug labels.

Pipeline
    1. Fetch candidate labels for each drug from the OpenFDA drug label API.
    2. Choose the best label (prescription, single ingredient, most sections).
    3. Extract the important sections and clean the text.
    4. Split sections into overlapping chunks.
    5. Embed chunks with nomic-embed-text (via Ollama).
    6. Store chunks + metadata in ChromaDB, and write an ingestion manifest that
       records exactly which sections were (and were not) retrieved.

The new database is built in a temporary folder and only replaces the existing
one when the build succeeds, so a failed run never destroys a working database.

Usage
    python ingest_drugs.py                         # build the full knowledge base
    python ingest_drugs.py --drugs metformin aspirin
    python ingest_drugs.py "side effects of metformin"   # test a search (as in the original demo)
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import requests
from langchain_core.documents import Document
from langchain_core.embeddings import Embeddings
from langchain_text_splitters import RecursiveCharacterTextSplitter

import config
from errors import IngestionError, MediAssistError, OpenFDAError
from health import load_manifest
from llm_services import (
    check_ollama,
    collection_count,
    get_embeddings,
    open_vector_store,
    release_vector_stores,
)

__all__ = ["OpenFDAClient", "build_knowledge_base", "load_manifest", "main"]

RX_PRODUCT_TYPE = "HUMAN PRESCRIPTION DRUG"
OTC_PRODUCT_TYPE = "HUMAN OTC DRUG"
RETRYABLE_STATUS = {429, 500, 502, 503, 504}


# =========================================================================== OpenFDA client


class OpenFDAClient:
    """Small OpenFDA drug-label client with retries and clear error reporting."""

    def __init__(self, session: requests.Session | None = None,
                 api_key: str | None = config.OPENFDA_API_KEY,
                 timeout: float = config.OPENFDA_TIMEOUT_SECONDS,
                 max_retries: int = config.OPENFDA_MAX_RETRIES,
                 backoff_seconds: float = 1.0,
                 sleep: Callable[[float], None] = time.sleep):
        self.session = session or requests.Session()
        self.api_key = api_key
        self.timeout = timeout
        self.max_retries = max_retries
        self.backoff_seconds = backoff_seconds
        self.sleep = sleep

    def search(self, query: str, limit: int = config.OPENFDA_CANDIDATE_LIMIT) -> list[dict]:
        """Run one label search. Returns [] when OpenFDA reports no matches (HTTP 404)."""
        params: dict[str, Any] = {"search": query, "limit": limit}
        if self.api_key:
            params["api_key"] = self.api_key

        last_problem = "unknown error"
        for attempt in range(1, self.max_retries + 1):
            try:
                resp = self.session.get(config.OPENFDA_URL, params=params, timeout=self.timeout)
            except requests.RequestException as exc:
                last_problem = f"network error: {exc.__class__.__name__}"
            else:
                if resp.status_code == 200:
                    try:
                        return resp.json().get("results", [])
                    except ValueError as exc:
                        raise OpenFDAError("OpenFDA returned invalid JSON.") from exc
                if resp.status_code == 404:  # OpenFDA's way of saying "no matches"
                    return []
                if resp.status_code not in RETRYABLE_STATUS:
                    raise OpenFDAError(
                        f"OpenFDA request failed with HTTP {resp.status_code}.",
                        fix="Check the search query or try again later.",
                    )
                last_problem = f"HTTP {resp.status_code}"
            if attempt < self.max_retries:
                self.sleep(self.backoff_seconds * 2 ** (attempt - 1))

        raise OpenFDAError(
            f"OpenFDA is unavailable after {self.max_retries} attempts ({last_problem}).",
            fix="Check your internet connection, or set OPENFDA_API_KEY if you are rate limited.",
        )

    def fetch_candidates(self, generic_name: str) -> list[dict]:
        """Prescription labels first, then any label, for a generic drug name."""
        name_query = f'openfda.generic_name:"{generic_name}"'
        rx = self.search(f'{name_query} AND openfda.product_type:"{RX_PRODUCT_TYPE}"')
        anything = self.search(name_query)
        seen, merged = set(), []
        for label in rx + anything:
            key = label.get("set_id") or label.get("id") or id(label)
            if key not in seen:
                seen.add(key)
                merged.append(label)
        return merged


# =========================================================================== label selection


def _generic_names(label: dict) -> list[str]:
    return [n.lower() for n in label.get("openfda", {}).get("generic_name", [])]


def is_single_ingredient(label: dict, generic_name: str) -> bool:
    names = _generic_names(label)
    if len(names) != 1:
        return False
    name = names[0]
    return generic_name.lower() in name and not any(s in name for s in (" and ", ",", "/", ";"))


def is_prescription(label: dict) -> bool:
    return RX_PRODUCT_TYPE in label.get("openfda", {}).get("product_type", [])


def core_sections_present(label: dict) -> list[str]:
    """Which of the six core sections the label actually contains."""
    present = []
    for fld in config.CORE_SECTION_FIELDS:
        if fld == "warnings":
            if label.get("warnings") or label.get("warnings_and_cautions") or label.get("boxed_warning"):
                present.append(fld)
        elif label.get(fld):
            present.append(fld)
    return present


def select_best_label(candidates: list[dict], generic_name: str) -> dict | None:
    """Pick the most useful label for the drug.

    Ranking: names the drug > single ingredient > prescription > more core
    sections > most recent. Combination products are used only as a last resort.
    """
    matching = [c for c in candidates if any(generic_name.lower() in n for n in _generic_names(c))]
    if not matching:
        return None

    def rank(label: dict) -> tuple:
        return (
            is_single_ingredient(label, generic_name),
            is_prescription(label),
            len(core_sections_present(label)),
            label.get("effective_time", ""),
        )

    return max(matching, key=rank)


# =========================================================================== text processing

# Header text that OpenFDA leaves at the start of a section, e.g. "6 ADVERSE REACTIONS".
_SECTION_HEADER = re.compile(
    r"^\s*(?:\d+(?:\.\d+)*\s*)?"
    r"(?:indications?\s*(?:and|&)\s*usage|dosage\s*(?:and|&)\s*administration|"
    r"boxed\s*warning|warnings?\s*(?:and|&)\s*precautions|warnings?|precautions|"
    r"adverse\s*reactions|drug\s*interactions|contraindications|purpose|uses|"
    r"do\s*not\s*use|ask\s*a\s*doctor(?:\s*or\s*pharmacist)?(?:\s*before\s*use)?(?:\s*if)?|"
    r"when\s*using\s*this\s*product|stop\s*use\s*and\s*ask\s*a\s*doctor\s*if|"
    r"if\s*pregnant\s*or\s*breast[- ]feeding)"
    r"\s*(?:section)?\s*[:.]?\s*",
    re.IGNORECASE,
)


_BULLETS = re.compile(r"\s*[\u25a0\u25cf\u25aa\u25c6\u2022\u25a1\u2610\u2713\u27a2]\s*")
# OTC labels often repeat their opening words: "Ask a doctor before use if Ask a doctor before use if ..."
_REPEATED_OPENING = re.compile(r"^(?P<p>\S.{2,80}?)\s+(?P=p)(?=\s|$)", re.IGNORECASE)


def clean_text(text: str, strip_header: bool = True) -> str:
    """Normalise label text.

    * collapse whitespace, turn bullet symbols (e.g. "\u25a0") into "- " list lines
    * remove an opening phrase that OpenFDA repeats ("Warnings Warnings ...")
    * strip_header=True (prescription sections): drop a leading section header such
      as "6 ADVERSE REACTIONS". OTC sections keep their opening sentence, because
      "Ask a doctor before use if you are taking ..." is content, not a header.
    """
    text = text.replace("\u00a0", " ")
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    text = re.sub(r"\s*\n\s*", "\n", text).strip()
    text = _REPEATED_OPENING.sub(lambda m: m.group("p"), text, count=1)
    text = _BULLETS.sub("\n- ", text).strip()
    text = text.lstrip("- \n") if text.startswith("- ") else text
    if not strip_header:
        return text
    stripped = _SECTION_HEADER.sub("", text, count=1).lstrip("-: \n")
    # Only accept the header removal if real content remains.
    return stripped if len(stripped) >= 20 else text


def label_source_urls(label: dict) -> tuple[str, str]:
    """(human-readable DailyMed page, OpenFDA API URL) for a label."""
    set_id = label.get("set_id", "")
    if not set_id:
        return config.OPENFDA_URL, config.OPENFDA_URL
    return (
        config.DAILYMED_SETID_URL.format(set_id=set_id),
        f'{config.OPENFDA_URL}?search=set_id:"{set_id}"',
    )


def label_to_documents(label: dict, drug: str) -> list[Document]:
    """One Document per non-empty section, with provenance metadata."""
    openfda = label.get("openfda", {})
    generic = (openfda.get("generic_name") or [drug])[0]
    label_type = "Rx" if is_prescription(label) else "OTC"
    source_url, api_url = label_source_urls(label)

    sections = dict(config.RX_SECTIONS)
    if label_type == "OTC":
        sections.update(config.OTC_SECTIONS)

    docs = []
    for fld, title in sections.items():
        raw = label.get(fld)
        if not raw:
            continue
        text = clean_text("\n".join(raw) if isinstance(raw, list) else str(raw),
                          strip_header=fld not in config.OTC_SECTIONS)
        if not text:
            continue
        docs.append(Document(
            page_content=text,
            metadata={
                "drug": drug.lower(),
                "generic_name": generic.lower(),
                "brands": ", ".join(openfda.get("brand_name", [])[:5]),
                "section": title,
                "section_field": fld,
                "label_type": label_type,
                "set_id": label.get("set_id", ""),
                "effective_time": label.get("effective_time", ""),
                "source": source_url,
                "openfda_url": api_url,
            },
        ))
    return docs


def chunk_documents(docs: list[Document],
                    chunk_size: int = config.CHUNK_SIZE,
                    chunk_overlap: int = config.CHUNK_OVERLAP,
                    min_chars: int = config.MIN_CHUNK_CHARS) -> list[Document]:
    """Split sections into chunks, each prefixed with its drug and section.

    The prefix keeps every chunk self-describing, which helps both the
    embedding search and the LLM when chunks are shown out of context.
    """
    splitter = RecursiveCharacterTextSplitter(chunk_size=chunk_size, chunk_overlap=chunk_overlap)
    chunks = []
    for chunk in splitter.split_documents(docs):
        if len(chunk.page_content.strip()) < min_chars:
            continue
        meta = chunk.metadata
        chunk.page_content = (
            f"Drug: {meta['drug']} ({meta['generic_name']}) | Section: {meta['section']}\n"
            f"{chunk.page_content.strip()}"
        )
        chunks.append(chunk)
    # Stable per-drug/section chunk numbering (useful for source display/debugging).
    counters: dict[tuple, int] = {}
    for chunk in chunks:
        key = (chunk.metadata["drug"], chunk.metadata["section_field"])
        index = counters.get(key, 0)
        chunk.metadata["chunk_index"] = index
        counters[key] = index + 1
    return chunks


# =========================================================================== build


@dataclass
class DrugReport:
    """What happened to one drug during ingestion (stored in the manifest)."""
    drug: str
    status: str = "pending"  # ok | not_found | error
    generic_name: str = ""
    label_type: str = ""
    set_id: str = ""
    source_url: str = ""
    sections: list[str] = field(default_factory=list)
    core_sections_missing: list[str] = field(default_factory=list)
    chunks: int = 0
    error: str = ""


def collect_documents(drugs: list[str], client: OpenFDAClient,
                      log: Callable[[str], None] = print,
                      delay: float = config.OPENFDA_REQUEST_DELAY) -> tuple[list[Document], list[DrugReport]]:
    """Fetch and convert labels for all drugs. Per-drug failures are recorded, not fatal."""
    all_docs: list[Document] = []
    reports: list[DrugReport] = []
    for i, drug in enumerate(drugs):
        report = DrugReport(drug=drug.lower())
        reports.append(report)
        log(f"[{i + 1}/{len(drugs)}] {drug}: fetching label ...")
        try:
            label = select_best_label(client.fetch_candidates(drug), drug)
        except OpenFDAError as exc:
            report.status, report.error = "error", exc.message
            log(f"    ! {exc.message}")
            continue
        if label is None:
            report.status = "not_found"
            log("    - no matching label found, skipped")
            continue

        docs = label_to_documents(label, drug)
        present = core_sections_present(label)
        report.status = "ok"
        report.generic_name = docs[0].metadata["generic_name"] if docs else drug
        report.label_type = "Rx" if is_prescription(label) else "OTC"
        report.set_id = label.get("set_id", "")
        report.source_url = label_source_urls(label)[0]
        report.sections = [d.metadata["section"] for d in docs]
        report.core_sections_missing = [
            config.RX_SECTIONS[f] for f in config.CORE_SECTION_FIELDS if f not in present
        ]
        all_docs.extend(docs)
        missing = f", missing: {', '.join(report.core_sections_missing)}" if report.core_sections_missing else ""
        log(f"    + {report.label_type} label, {len(docs)} sections{missing}")
        if delay and i < len(drugs) - 1:
            time.sleep(delay)
    return all_docs, reports


def _remove_dir(path: Path, attempts: int = 5) -> None:
    """Delete a folder, retrying briefly (Windows may hold file handles)."""
    for attempt in range(attempts):
        if not path.exists():
            return
        try:
            shutil.rmtree(path)
            return
        except OSError:
            release_vector_stores()
            time.sleep(0.5 * (attempt + 1))
    shutil.rmtree(path)  # final attempt raises a real error


def _rename_with_retry(src: Path, dst: Path, attempts: int = 8) -> None:
    """Rename a folder, retrying while Windows briefly locks new files
    (e.g. antivirus scanning a freshly written database)."""
    for attempt in range(attempts):
        try:
            src.rename(dst)
            return
        except OSError:
            if attempt == attempts - 1:
                raise
            release_vector_stores()
            time.sleep(0.5 * (attempt + 1))


def _swap_in_new_db(tmp_dir: Path, db_dir: Path) -> None:
    """Replace db_dir with tmp_dir, keeping the old DB until the swap succeeds."""
    backup = db_dir.with_name(db_dir.name + ".old")
    _remove_dir(backup)
    try:
        if db_dir.exists():
            _rename_with_retry(db_dir, backup)
        _rename_with_retry(tmp_dir, db_dir)
    except OSError as exc:
        if backup.exists() and not db_dir.exists():
            backup.rename(db_dir)  # roll back
        raise IngestionError(
            f"Could not replace the database folder ({exc}). The previous database was kept.",
            fix="Close any running MediAssist app (Streamlit) and run the ingestion again.",
        ) from exc
    _remove_dir(backup)


def build_knowledge_base(drugs: list[str] | None = None,
                         db_dir: Path = config.DB_DIR,
                         client: OpenFDAClient | None = None,
                         embeddings: Embeddings | None = None,
                         chunk_size: int = config.CHUNK_SIZE,
                         chunk_overlap: int = config.CHUNK_OVERLAP,
                         log: Callable[[str], None] = print,
                         request_delay: float = config.OPENFDA_REQUEST_DELAY) -> dict:
    """Run the full ingestion pipeline and return the manifest."""
    drugs = drugs or config.DRUGS
    db_dir = Path(db_dir)
    client = client or OpenFDAClient()
    if embeddings is None:
        check_ollama([config.EMBED_MODEL])  # fail fast, before downloading anything
        embeddings = get_embeddings()

    docs, reports = collect_documents(drugs, client, log=log, delay=request_delay)
    if not docs:
        raise IngestionError(
            "No drug label sections were retrieved, so the knowledge base was not changed.",
            fix="Check your internet connection and the drug names, then run again.",
        )

    chunks = chunk_documents(docs, chunk_size, chunk_overlap)
    for report in reports:
        report.chunks = sum(1 for c in chunks if c.metadata["drug"] == report.drug)
    log(f"Collected {len(docs)} sections -> {len(chunks)} chunks "
        f"(chunk_size={chunk_size}, overlap={chunk_overlap}). Embedding ...")

    tmp_dir = db_dir.with_name(db_dir.name + ".tmp")
    _remove_dir(tmp_dir)
    try:
        store = open_vector_store(tmp_dir, embeddings, create=True)
        batch = config.EMBED_BATCH_SIZE
        for start in range(0, len(chunks), batch):
            store.add_documents(chunks[start:start + batch])
            log(f"    embedded {min(start + batch, len(chunks))}/{len(chunks)}")
        stored = collection_count(store)
        del store
    except Exception as exc:  # embedding/storage failure: keep the old DB
        release_vector_stores()
        _remove_dir(tmp_dir)
        if isinstance(exc, MediAssistError):
            raise
        raise IngestionError(
            f"Embedding or storing chunks failed: {exc}. The previous database was kept.",
            fix=f"Make sure Ollama is running and `ollama pull {config.EMBED_MODEL}` was done.",
        ) from exc

    manifest = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "source": "OpenFDA drug label API (api.fda.gov/drug/label.json)",
        "embed_model": config.EMBED_MODEL,
        "collection": config.COLLECTION_NAME,
        "chunk_size": chunk_size,
        "chunk_overlap": chunk_overlap,
        "total_sections": len(docs),
        "total_chunks": stored,
        "drugs": {r.drug: r.__dict__ for r in reports},
    }
    (tmp_dir / config.MANIFEST_PATH.name).write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    release_vector_stores()
    _swap_in_new_db(tmp_dir, db_dir)
    log(f"Done. {stored} chunks for {sum(r.status == 'ok' for r in reports)}/{len(reports)} drugs "
        f"saved to {db_dir}")
    return manifest


# =========================================================================== CLI


def test_search(question: str, k: int = 3) -> None:
    """Print the closest chunks for a question (quick retrieval check)."""
    store = open_vector_store()
    for doc, score in store.similarity_search_with_relevance_scores(question, k=k):
        print("-" * 70)
        print(f"relevance={score:.3f}  {doc.metadata['drug']} | {doc.metadata['section']}")
        print(doc.page_content[:400])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build the MediAssist knowledge base from OpenFDA.")
    parser.add_argument("question", nargs="*", help="if given, run a test search instead of building")
    parser.add_argument("--drugs", nargs="+", help="ingest only these drugs (default: config.DRUGS)")
    parser.add_argument("--chunk-size", type=int, default=config.CHUNK_SIZE)
    parser.add_argument("--chunk-overlap", type=int, default=config.CHUNK_OVERLAP)
    args = parser.parse_args(argv)

    try:
        if args.question:
            test_search(" ".join(args.question))
        else:
            manifest = build_knowledge_base(args.drugs, chunk_size=args.chunk_size,
                                            chunk_overlap=args.chunk_overlap)
            problems = {d: r for d, r in manifest["drugs"].items() if r["status"] != "ok"}
            if problems:
                print("Drugs not ingested: " + ", ".join(f"{d} ({r['status']})" for d, r in problems.items()))
    except MediAssistError as exc:
        print(f"ERROR: {exc.message}", file=sys.stderr)
        if exc.fix:
            print(f"Fix:   {exc.fix}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
