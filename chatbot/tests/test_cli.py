"""Tests for the command-line chatbot (chatbot_demo.py). All offline."""

from __future__ import annotations

import pytest

from demo import chatbot_demo as cli
import patient_database as pdb
import rag_pipeline as rp
from errors import OllamaConnectionError, PatientDataError
from fakes import KeywordEmbeddings, RecordingChatModel
from llm_services import open_vector_store, release_vector_stores
from medical_assistant import MediAssistant
from test_patient_database import TEST_DATA
from test_rag import build_docs, offline_fda


@pytest.fixture(scope="module")
def store(tmp_path_factory):
    kb = open_vector_store(tmp_path_factory.mktemp("kb"), KeywordEmbeddings(), create=True)
    kb.add_documents(build_docs())
    yield kb
    release_vector_stores()


@pytest.fixture
def assistant(store):
    rag = rp.RAGPipeline(store=store, llm=RecordingChatModel(), threshold=0.25, filtered_threshold=0.05)
    return MediAssistant(patient_session=pdb.PatientDatabase.from_dict(TEST_DATA).session("P001"), rag=rag)


@pytest.fixture(autouse=True)
def offline_status(monkeypatch):
    monkeypatch.setattr(cli, "list_ollama_models", lambda timeout=2: {"llama3.2", "nomic-embed-text"})
    monkeypatch.setattr(cli, "load_manifest", lambda *a, **k: {"total_chunks": 594})


def run(assistant, argv=None, inputs=()):
    out: list[str] = []
    queue = list(inputs)

    def fake_input(prompt):
        if not queue:
            raise EOFError
        return queue.pop(0)

    code = cli.main(argv=argv or [], input_fn=fake_input, out=out.append, assistant=assistant)
    return code, "\n".join(out)


def test_markdown_is_converted_for_the_terminal():
    md = "#### Ibuprofen + Metformin\n> ℹ️ **Note** here\n_This is italic._ and `code`"
    assert cli.to_terminal(md) == "── Ibuprofen + Metformin ──\n  ℹ️ Note here\nThis is italic. and code"


def test_one_shot_patient_question(assistant):
    code, out = run(assistant, ["What", "is", "my", "medication", "schedule?"])
    assert code == 0
    assert "[📋 Your patient profile]" in out and "8:00 AM: Metformin" in out
    assert "**" not in out


def test_one_shot_general_question_prints_sources(assistant):
    code, out = run(assistant, ["What is Metformin used for?"])
    assert code == 0 and "[📚 FDA drug labels]" in out
    assert "Sources:\n  - Metformin - Indications and Usage (https://dailymed" in out


def test_one_shot_unrecognised_medication_says_no_match(assistant):
    code, out = run(assistant, ["What is Limitless?"])
    assert code == 0 and "[🔍 No match found]" in out and "[📚 FDA drug labels]" not in out
    assert "No verified matching single-ingredient product label" in out and "Sources:" not in out


def test_one_shot_error_returns_1_with_fix():
    def broken():
        raise OllamaConnectionError("Cannot connect to Ollama.", fix="ollama serve")
    a = MediAssistant(patient_session=pdb.PatientDatabase.from_dict(TEST_DATA).session("P001"),
                      rag_factory=broken)
    code, out = run(a, ["What is aspirin used for?"])
    assert code == 1 and "Cannot connect to Ollama." in out and "How to fix it: ollama serve" in out


def test_interactive_session_with_commands(assistant):
    code, out = run(assistant, inputs=[
        "help", "profile", "", "What is Metformin used for?", "sources", "What is Sara taking?", "exit"])
    assert code == 0
    assert "Ollama: ready | Knowledge base: 594 chunks" in out                    # status at start
    assert "Patient: Ahmed, 45 years (SAMPLE DATA, not a real patient)" in out    # profile
    assert "Commands: help" in out                                                # help
    assert "  - Metformin - Indications and Usage" in out                         # sources command
    assert "[🔒 Privacy protected]" in out                                        # privacy via CLI
    assert out.rstrip().endswith("always check with your doctor or pharmacist.")


def test_end_of_input_exits_cleanly(assistant):
    code, out = run(assistant, inputs=["What medications am I taking?"])  # then EOF
    assert code == 0 and "Metformin" in out and "Goodbye" in out


def test_sources_command_without_sources(assistant):
    _, out = run(assistant, inputs=["What medications am I taking?", "sources", "exit"])
    assert "The last answer had no drug-label sources." in out


def test_startup_failure_is_reported(monkeypatch):
    def fail():
        raise PatientDataError("The patient database file was not found.", fix="Restore sample_patients.json")
    monkeypatch.setattr(cli, "MediAssistant", fail)
    code, out = run(None, ["hi"])
    assert code == 1 and "could not start" in out and "Restore sample_patients.json" in out


def test_status_when_services_are_missing(monkeypatch):
    def down(timeout=2):
        raise OllamaConnectionError("down")
    monkeypatch.setattr(cli, "list_ollama_models", down)
    monkeypatch.setattr(cli, "load_manifest", lambda *a, **k: None)
    status = cli.system_status()
    assert "not running" in status and "python ingest_drugs.py" in status
