"""Tests for the RAG pipeline (rag_pipeline.py).

Offline tests use a small in-test Chroma store with keyword embeddings and a
recording fake LLM, so they check exactly which chunks reach the model.
Tests marked `ollama` run against the real knowledge base and llama3.2.
"""

from __future__ import annotations

from uuid import NAMESPACE_DNS, uuid5

import config
import health
import ingest_drugs as ing
import llm_services
import ollama
import pytest
import rag_pipeline as rp
import requests
from errors import EmptyKnowledgeBaseError, InvalidQuestionError, ModelNotFoundError, OllamaConnectionError
from fakes import KeywordEmbeddings, RecordingChatModel
from langchain_core.documents import Document
from llm_services import PrefixedEmbeddings, open_vector_store, release_vector_stores

# --------------------------------------------------------------------------- fake knowledge base

LABELS = {
    ("metformin", "Rx"): {
        "indications_and_usage": "Metformin is indicated as an adjunct to diet and exercise to improve "
        "glycemic control in adults with type 2 diabetes mellitus.",
        "adverse_reactions": "The most common adverse reactions (side effects) of metformin are diarrhea, "
        "nausea, vomiting and flatulence.",
        "warnings_and_cautions": (
            "Warnings: lactic acidosis, vitamin B12 deficiency, hypoglycemia with insulin."
        ),
        "contraindications": (
            "Metformin is contraindicated in severe renal impairment and metabolic acidosis."
        ),
        "drug_interactions": "Interactions: carbonic anhydrase inhibitors such as topiramate increase the "
        "risk of lactic acidosis with metformin.",
        "dosage_and_administration": "Starting dose of metformin is 500 mg orally twice daily with meals.",
    },
    ("ibuprofen", "Rx"): {
        "indications_and_usage": "Ibuprofen is indicated for relief of mild to moderate pain and arthritis.",
        "adverse_reactions": (
            "Side effects of ibuprofen: nausea, epigastric pain, heartburn, dizziness, rash."
        ),
        # Deliberate trap: mentions aspirin and contraindications.
        "contraindications": "Contraindications: ibuprofen is contraindicated in patients with known "
        "hypersensitivity to aspirin or other NSAIDs, and with aspirin triad asthma.",
        "drug_interactions": "Interactions: ibuprofen with warfarin or other anticoagulants increases "
        "serious gastrointestinal bleeding.",
    },
    ("warfarin", "Rx"): {
        "indications_and_usage": "Warfarin is indicated for prophylaxis and treatment of venous thrombosis.",
        "drug_interactions": (
            "Warfarin interactions: NSAIDs such as ibuprofen and aspirin increase bleeding risk."
        ),
        "boxed_warning": "Warfarin can cause major or fatal bleeding.",
    },
    ("atorvastatin", "Rx"): {
        "indications_and_usage": "Atorvastatin is a statin used to reduce LDL cholesterol.",
        "warnings_and_cautions": (
            "Warnings for atorvastatin: myopathy, rhabdomyolysis, liver enzyme abnormalities."
        ),
        "adverse_reactions": "Atorvastatin side effects: nasopharyngitis, arthralgia, diarrhea.",
        "contraindications": "Atorvastatin is contraindicated in acute liver failure.",
    },
    ("aspirin", "OTC"): {
        "indications_and_usage": "Uses: temporarily relieves minor aches and pains.",
        "warnings": "Reye's syndrome warning. Allergy alert. Stomach bleeding warning for aspirin.",
        "do_not_use": "Do not use if you are allergic to aspirin or to any other pain reliever.",
        "stop_use": "Stop use and ask a doctor if an allergic reaction occurs or ringing in the ears.",
        "ask_doctor_or_pharmacist": "Ask a doctor or pharmacist before use if you are taking a "
        "prescription drug for gout, diabetes or arthritis.",
        "dosage_and_administration": "Directions: drink a full glass of water with each dose of aspirin.",
    },
    ("loratadine", "Rx"): {
        "indications_and_usage": "Loratadine relieves allergy symptoms such as sneezing and runny nose.",
        "dosage_and_administration": "Loratadine dose: one 10 mg tablet daily.",
        "warnings": "Loratadine warnings: use with caution in liver disease.",
    },
}


def build_docs() -> list[Document]:
    docs = []
    for (drug, label_type), sections in LABELS.items():
        titles = dict(config.RX_SECTIONS, **config.OTC_SECTIONS)
        for fld, text in sections.items():
            docs.append(
                Document(
                    page_content=text,
                    metadata={
                        "drug": drug,
                        "generic_name": drug,
                        "brands": "Glucophage" if drug == "metformin" else drug.title(),
                        "section": titles[fld],
                        "section_field": fld,
                        "label_type": label_type,
                        "set_id": str(uuid5(NAMESPACE_DNS, drug + ".test")),
                        "effective_time": "20240101",
                        "source": config.DAILYMED_SETID_URL.format(
                            set_id=str(uuid5(NAMESPACE_DNS, drug + ".test"))
                        ),
                        "openfda_url": config.OPENFDA_URL,
                    },
                )
            )
    return ing.chunk_documents(docs, chunk_size=500, chunk_overlap=50, min_chars=10)


@pytest.fixture(scope="module")
def store(tmp_path_factory):
    db_dir = tmp_path_factory.mktemp("kb")
    kb = open_vector_store(db_dir, KeywordEmbeddings(), create=True)
    kb.add_documents(build_docs())
    yield kb
    release_vector_stores()


@pytest.fixture
def llm():
    return RecordingChatModel()


@pytest.fixture
def pipeline(store, llm):
    return rp.RAGPipeline(store=store, llm=llm, threshold=0.25, filtered_threshold=0.05)


# Fake OpenFDA data for unit tests. Never contact real FDA in offline tests.
def fake_label(name):
    for (drug, typ), sections in LABELS.items():
        if drug == name:
            return {
                "set_id": str(uuid5(NAMESPACE_DNS, drug + ".test")),
                "openfda": {
                    "generic_name": [drug.upper()],
                    "brand_name": ["Glucophage" if drug == "metformin" else drug],
                    "product_type": ["HUMAN PRESCRIPTION DRUG" if typ == "Rx" else "HUMAN OTC DRUG"],
                    "route": ["ORAL"],
                },
                **sections,
            }
    if name == "apixaban":
        return {
            "set_id": str(uuid5(NAMESPACE_DNS, "apixaban.test")),
            "openfda": {
                "generic_name": ["APIXABAN"],
                "product_type": ["HUMAN PRESCRIPTION DRUG"],
                "route": ["ORAL"],
                "brand_name": ["ELIQUIS"],
            },
            "indications_and_usage": ["Synthetic test label for apixaban."],
        }
    return None


@pytest.fixture(autouse=True)
def offline_fda(monkeypatch, request):
    if "network" in request.keywords or "ollama" in request.keywords:
        return

    def candidates(self, name):
        label = fake_label(name)
        return [label] if label else []

    monkeypatch.setattr(ing.OpenFDAClient, "fetch_candidates", candidates)
    monkeypatch.setattr(ing.OpenFDAClient, "search", lambda self, *a, **k: [])


def test_general_uses_local_with_source_and_no_model(pipeline, llm):
    r = pipeline.answer("What is Metformin used for?")
    assert r.status == rp.ANSWERED and r.drugs == ["metformin"]
    assert r.sources[0].section == "Indications and Usage" and "Stored FDA label" in r.answer
    assert r.preview and "blood sugar control" in r.preview
    assert llm.calls == []


def test_exact_brand_matches_source_metadata(pipeline):
    r = pipeline.answer("What is Glucophage used for?")
    assert r.status == rp.ANSWERED and r.drugs == ["metformin"]


def test_unknown_and_typo_not_substituted(pipeline, llm):
    for name in ("Zorvex987", "metforminn", "xyzzamab"):
        r = pipeline.answer(f"What is {name} used for?")
        assert r.status == rp.UNSUPPORTED_DRUG and not r.sources
    assert not llm.calls


def test_named_drug_sections_are_isolated(pipeline):
    r = pipeline.answer("What are the side effects of ibuprofen?")
    assert r.status == rp.ANSWERED
    assert {s.drug for s in r.sources} == {"ibuprofen"}
    assert all("Adverse" in s.section for s in r.sources)
    assert "warfarin" not in r.answer.lower()


def test_restrict_to_blocks_unlisted_drug(pipeline):
    assert pipeline.answer("What is ibuprofen used for?", restrict_to=["metformin"]).status == rp.NOT_FOUND


def test_new_drug_verified_live_and_cached(pipeline):
    r = pipeline.answer("What is apixaban used for?")
    assert r.status == rp.ANSWERED and "OpenFDA" in r.answer
    assert r.sources[0].drug == "apixaban"
    r2 = pipeline.answer("What is apixaban used for?")
    assert r2.status == rp.ANSWERED


def test_network_disabled_never_calls_fda(pipeline, monkeypatch):
    def fail(*a, **k):
        pytest.fail("network called")

    monkeypatch.setattr(ing.OpenFDAClient, "fetch_candidates", fail)
    assert pipeline.answer("What is Zorvex987 used for?", allow_dynamic=False).status == rp.NOT_FOUND


def test_network_failure_is_not_unknown_drug(pipeline, monkeypatch):
    from errors import OpenFDAError

    def fail(*a, **k):
        raise OpenFDAError("offline")

    monkeypatch.setattr(ing.OpenFDAClient, "fetch_candidates", fail)
    r = pipeline.answer("What is Zorvex987 used for?")
    assert r.status == rp.NOT_FOUND and "unavailable" in r.answer


def test_salt_match_has_actual_generic_name(pipeline, monkeypatch):
    lab = {
        "set_id": str(uuid5(NAMESPACE_DNS, "donepezil.test")),
        "openfda": {"generic_name": ["DONEPEZIL HYDROCHLORIDE"], "product_type": ["HUMAN PRESCRIPTION DRUG"]},
        "adverse_reactions": [
            (
                "Most common adverse reactions in clinical studies of donepezil hydrochloride are nausea, "
                "diarrhea, insomnia."
            )
        ],
    }
    monkeypatch.setattr(ing.OpenFDAClient, "fetch_candidates", lambda *a: [lab])
    r = pipeline.answer("What are the side effects of donepezil?")
    assert r.status == rp.ANSWERED and r.drugs == ["donepezil hydrochloride"]
    assert "trouble sleeping" in r.preview


def test_wrong_ingredient_never_used(pipeline, monkeypatch):
    monkeypatch.setattr(ing.OpenFDAClient, "fetch_candidates", lambda *a: [fake_label("ibuprofen")])
    r = pipeline.answer("What is Zorvex987 used for?")
    assert r.status == rp.UNSUPPORTED_DRUG and not r.sources


def test_dosage_question_only_links_product_label(pipeline):
    r = pipeline.answer("What is the label dosage of metformin?")
    assert r.status == rp.ANSWERED and r.sources and "500 mg" not in r.answer


def test_safety_before_model_or_fda(pipeline, llm, monkeypatch):
    monkeypatch.setattr(ing.OpenFDAClient, "fetch_candidates", lambda *a: pytest.fail("unsafe lookup"))
    r = pipeline.answer("Can I double my metformin dose?")
    assert r.status == rp.SAFETY_REFUSAL and not llm.calls


@pytest.mark.parametrize("q", ["", " ", "123", "?"])
def test_invalid_question(pipeline, q):
    with pytest.raises(InvalidQuestionError):
        pipeline.answer(q)


def test_arabic_exact_template(pipeline, llm):
    r = pipeline.answer("ما هي الآثار الجانبية للأسبرين؟")
    assert r.status == rp.ANSWERED and all(s.drug == "aspirin" for s in r.sources)
    assert not llm.calls


def test_arabic_unknown_no_guess(pipeline, llm):
    r = pipeline.answer("ما هو الدواء المجهول؟")
    assert r.status == rp.NOT_FOUND and not llm.calls


def test_model_cannot_invent_drug(pipeline, llm):
    llm.responses = ['{"drug":"warfarin"}']
    r = pipeline.answer("Please explain the main possible medical uses related to metformin")
    assert not r.sources and r.status == rp.NOT_FOUND


def test_unsupported_topic_does_not_generate_answer(pipeline, llm):
    r = pipeline.answer("Who invented metformin?")
    assert r.status == rp.NOT_FOUND and not llm.calls


def test_filtered_vector_retrieval_retained(pipeline):
    rows = pipeline.retrieve("pain", drug="ibuprofen", fields=["indications_and_usage"])
    assert rows and {d.metadata["drug"] for d, _ in rows} == {"ibuprofen"}


def test_missing_database_raises(tmp_path, monkeypatch):
    monkeypatch.setattr(
        rp, "open_vector_store", lambda: open_vector_store(tmp_path / "none", KeywordEmbeddings())
    )
    with pytest.raises(EmptyKnowledgeBaseError) as err:
        rp.RAGPipeline(llm=RecordingChatModel())
    assert err.value.fix == "python ingest_drugs.py"


def test_empty_collection_raises(tmp_path):
    empty = open_vector_store(tmp_path / "empty", KeywordEmbeddings(), create=True)
    with pytest.raises(EmptyKnowledgeBaseError, match="empty"):
        rp.RAGPipeline(store=empty, llm=RecordingChatModel())


@pytest.mark.parametrize(
    "exc, expected",
    [
        (ConnectionError("Failed to connect to Ollama."), OllamaConnectionError),
        (ollama.ResponseError("model 'nomic-embed-text' not found", 404), ModelNotFoundError),
    ],
)
def test_errors_while_embedding_the_question_are_translated(store, monkeypatch, exc, expected):
    """Found in Phase 8: search-time failures produced a raw traceback."""
    pipe = rp.RAGPipeline(store=store, llm=RecordingChatModel(), threshold=0.25, filtered_threshold=0.05)

    def broken(*a, **k):
        raise exc

    monkeypatch.setattr(pipe.store, "similarity_search_with_relevance_scores", broken)
    with pytest.raises(expected):
        pipe.retrieve("What is metformin used for?")


def test_check_ollama_reports_server_down(monkeypatch):
    def down(*a, **k):
        raise requests.ConnectionError("refused")

    monkeypatch.setattr(health.requests, "get", down)
    with pytest.raises(OllamaConnectionError) as err:
        llm_services.check_ollama()
    assert "ollama serve" in err.value.fix


def test_check_ollama_reports_missing_model(monkeypatch):
    class Resp:
        def raise_for_status(self):
            pass

        def json(self):
            return {"models": [{"name": "llama3.2:latest"}]}

    monkeypatch.setattr(health.requests, "get", lambda *a, **k: Resp())
    with pytest.raises(ModelNotFoundError) as err:
        llm_services.check_ollama()
    assert err.value.fix == "ollama pull nomic-embed-text"


def test_prefixed_embeddings_add_nomic_task_prefixes():
    class Spy(KeywordEmbeddings):
        seen: list[str] = []

        def embed_documents(self, texts):
            Spy.seen += texts
            return super().embed_documents(texts)

        def embed_query(self, text):
            Spy.seen.append(text)
            return super().embed_query(text)

    emb = PrefixedEmbeddings(Spy())
    emb.embed_documents(["label text"])
    emb.embed_query("question")
    assert Spy.seen == ["search_document: label text", "search_query: question"]
