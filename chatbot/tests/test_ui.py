"""Tests for the Streamlit interface (chatbot_ui.py) using Streamlit's AppTest.

Offline: the real UI script runs with a fake knowledge base, fake LLM and
fictional patient records swapped in, so every screen state can be checked
(including errors) without Ollama.
"""

from __future__ import annotations

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

import health
import medical_assistant
import patient_database as pdb
import rag_pipeline as rp
from errors import OllamaConnectionError, PatientDataError
from fakes import KeywordEmbeddings, RecordingChatModel
from llm_services import open_vector_store, release_vector_stores
from test_patient_database import TEST_DATA
from test_rag import build_docs, offline_fda

SCRIPT = "../chatbot_ui.py"
RealAssistant = medical_assistant.MediAssistant  # keep before tests patch the module attribute
MANIFEST = {"generated_at": "2026-12-26T10:00:00+00:00", "total_chunks": 594,
            "drugs": {f"d{i}": {"status": "ok"} for i in range(20)}}


@pytest.fixture(scope="module")
def store(tmp_path_factory):
    kb = open_vector_store(tmp_path_factory.mktemp("kb"), KeywordEmbeddings(), create=True)
    kb.add_documents(build_docs())
    yield kb
    release_vector_stores()


@pytest.fixture
def app(monkeypatch, store):
    """Start the UI with fakes. Returns a function so tests can tweak the setup first."""
    def start(rag_factory=None, ollama_ok=True, manifest=MANIFEST, assistant_error=None):
        session = pdb.PatientDatabase.from_dict(TEST_DATA).session("P001")

        def build(**kwargs):
            if assistant_error:
                raise assistant_error
            if rag_factory:
                return RealAssistant(patient_session=session, rag_factory=rag_factory)
            rag = rp.RAGPipeline(store=store, llm=RecordingChatModel(), threshold=0.25, filtered_threshold=0.05)
            return RealAssistant(patient_session=session, rag=rag)

        def models(timeout=2):
            if not ollama_ok:
                raise OllamaConnectionError("down")
            return {"llama3.2", "nomic-embed-text"}

        monkeypatch.setattr(medical_assistant, "MediAssistant", build)
        monkeypatch.setattr(pdb, "load_session", lambda *a, **k: session)
        monkeypatch.setattr(health, "list_ollama_models", models)
        monkeypatch.setattr(health, "load_manifest", lambda *a, **k: manifest)
        st.cache_resource.clear()
        st.cache_data.clear()
        at = AppTest.from_file(SCRIPT, default_timeout=60)
        at.run()
        assert not at.exception, at.exception
        return at
    return start


def all_markdown(at) -> str:
    return "\n".join(m.value for m in at.markdown) + "\n" + "\n".join(m.value for m in at.sidebar.markdown)


def ask(at, question: str):
    at.chat_input[0].set_value(question).run()
    assert not at.exception, at.exception
    return at


# --------------------------------------------------------------------------- initial screen


def test_dashboard_renders_all_main_parts(app):
    at = app()
    text = all_markdown(at)
    assert "MediAssist" in text and "AI medication assistant" in text             # logo + title
    assert "Educational demo, not medical advice" in text                         # disclaimer
    assert "Welcome, Ahmed" in text                                               # welcome message
    assert "SAMPLE DATA" in text and "45 years" in text                           # patient sidebar
    assert "Metformin" in text and "500 mg · Twice daily" in text                 # medication list
    assert "8:00 AM" in text and "10:00 PM" in text                               # schedule
    assert "Ollama ready" in text and "20 drugs · 594 chunks" in text             # system status
    assert len(at.chat_input) == 1                                                # chat input
    suggestion_buttons = [b for b in at.button if b.key and b.key.startswith("welcome-")]
    assert len(suggestion_buttons) == 16                                          # suggested questions
    assert any(b.label == "What are my allergies?" for b in suggestion_buttons)
    assert any(b.label == "🗑️ Clear chat" for b in at.sidebar.button)             # clear chat


def test_status_shows_problems_clearly(app):
    at = app(ollama_ok=False, manifest=None)
    text = all_markdown(at)
    assert "Ollama is not running" in text and "Knowledge base not built" in text


# --------------------------------------------------------------------------- chatting


def test_suggestion_click_answers_from_patient_profile(app):
    at = app()
    next(b for b in at.button if b.label == "What medications am I taking?").click().run()
    assert len(at.chat_message) == 2
    text = all_markdown(at)
    assert "📋 Your patient profile" in text and "**Metformin**: 500 mg, Twice daily" in text


def test_general_answer_shows_badge_and_sources(app):
    at = ask(app(), "What is Metformin used for?")
    text = all_markdown(at)
    assert "📚 FDA drug labels" in text
    assert any(e.label.startswith("📚 Sources (1)") for e in at.expander)
    assert "Metformin · Indications and Usage" in text                            # sources panel + sidebar
    assert any("Sources used for the latest answer" in c.value for c in at.sidebar.caption)


def test_no_match_shows_no_match_badge_not_fda_labels(app):
    at = ask(app(), "What is Limitless?")
    text = all_markdown(at)
    assert "🔍 No match found" in text and "📚 FDA drug labels" not in text
    assert "No verified matching single-ingredient product label" in text
    assert not any(e.label.startswith("📚 Sources") for e in at.expander)


def test_mixed_answer_badge(app):
    at = ask(app(), "Can I take ibuprofen with my metformin?")
    assert "🔀 Profile + FDA labels · interaction check" in all_markdown(at)


def test_safety_and_privacy_badges(app):
    at = ask(app(), "Should I double my metformin dose?")
    assert "⚠️ Safety notice" in all_markdown(at)
    at = ask(at, "What is Sara taking?")
    assert "🔒 Privacy protected" in all_markdown(at)


def test_history_is_kept_and_clear_chat_resets_it(app):
    at = ask(app(), "What medications am I taking?")
    at = ask(at, "What is my medication schedule?")
    assert len(at.chat_message) == 4
    next(b for b in at.sidebar.button if b.label == "🗑️ Clear chat").click().run()
    assert len(at.chat_message) == 0 and "Welcome, Ahmed" in all_markdown(at)


# --------------------------------------------------------------------------- errors


def test_ollama_failure_shows_understandable_error_with_fix(app):
    def broken():
        raise OllamaConnectionError("Cannot connect to Ollama at http://localhost:11434.",
                                    fix="Start Ollama (open the Ollama app or run `ollama serve`).")
    at = ask(app(rag_factory=broken), "What is metformin used for?")
    assert any("Cannot connect to Ollama" in e.value for e in at.error)
    assert any("ollama serve" in c.value for c in at.code)
    assert "Something went wrong" in all_markdown(at)
    # Patient questions still work while the knowledge base is unavailable.
    at = ask(at, "What is my medication schedule?")
    assert "Your medication schedule" in all_markdown(at)


def test_startup_error_is_shown_instead_of_a_traceback(app, monkeypatch):
    err = PatientDataError("The patient database file was not found.", fix="Restore sample_patients.json")
    monkeypatch.setattr(medical_assistant, "MediAssistant", lambda **k: (_ for _ in ()).throw(err))
    st.cache_resource.clear()
    at = AppTest.from_file(SCRIPT, default_timeout=60)
    at.run()
    assert not at.exception
    assert any("could not start" in e.value for e in at.error)
    assert any("sample_patients.json" in c.value for c in at.code)


def test_missing_patient_file_is_reported(app, monkeypatch):
    app()  # warm caches with the normal setup first
    def missing(*a, **k):
        raise PatientDataError("The patient database file was not found.",
                               fix="Restore sample_patients.json in the demo/ folder (see README).")
    monkeypatch.setattr(pdb, "load_session", missing)
    st.cache_resource.clear()
    at = AppTest.from_file(SCRIPT, default_timeout=60)
    at.run()
    assert not at.exception
    assert any("patient database file was not found" in e.value for e in at.error)


def test_invalid_input_is_reported(app):
    at = ask(app(), "?!?")
    assert any("Please ask a question in words" in e.value for e in at.error)
