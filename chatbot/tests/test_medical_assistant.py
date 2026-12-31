"""New source-only contract. Original LLM-answer assertions archived in docs."""

import patient_database as pdb
import pytest
import rag_pipeline as rp
import test_rag
from errors import OllamaConnectionError
from medical_assistant import MediAssistant
from question_router import CLARIFY, GENERAL, MIXED, PATIENT
from test_patient_database import TEST_DATA

llm = test_rag.llm
pipeline = test_rag.pipeline
store = test_rag.store


@pytest.fixture
def assistant(pipeline):
    return MediAssistant(
        patient_session=pdb.PatientDatabase.from_dict(TEST_DATA).session("P001"), rag=pipeline
    )


@pytest.mark.parametrize(
    "question,expected",
    [
        ("How often should I take Metformin?", "Twice daily"),
        ("What is my prescribed dose of Atorvastatin?", "20 mg"),
        ("What medications am I taking?", "Metformin"),
        ("What is my medication schedule?", "8:00 AM"),
    ],
)
def test_record_only(assistant, llm, question, expected):
    r = assistant.ask(question)
    assert r.route == PATIENT and r.status == pdb.ANSWERED and expected in r.answer
    assert not r.sources and not llm.calls


def test_general_has_no_patient_information(assistant, llm):
    r = assistant.ask("What is metformin used for?")
    assert r.route == GENERAL and r.status == rp.ANSWERED
    assert "500 mg" not in r.answer and not r.used_patient_db and not llm.calls


def test_combined_reason_never_guesses_diagnosis(assistant):
    r = assistant.ask("Why am I taking Metformin?")
    assert r.route == MIXED and r.sources and "record does not say why" in r.answer and r.preview


def test_my_medications_label_info(assistant):
    r = assistant.ask("What are the side effects of my medications?")
    assert r.route == MIXED and r.used_patient_db and r.used_knowledge_base
    assert "Metformin" in r.answer


def test_interaction_is_source_only(assistant, llm):
    r = assistant.ask("Can I take ibuprofen with my metformin?")
    assert r.route == MIXED and r.mode == "interaction" and r.used_patient_db
    assert "cannot decide" in r.answer and "does not mean there is no interaction" in r.answer
    assert r.sources and not llm.calls


def test_unverified_medication_not_treated_as_prescribed(assistant):
    r = assistant.ask("Can I take ibuprofen with my warfarin?")
    assert r.route == MIXED and "not in your medication profile" in r.answer
    assert "5 mg" not in r.answer


def test_unknown_schedule_never_shows_other_medications(assistant):
    r = assistant.ask("How often should I take Zorvex987?")
    assert r.route == PATIENT and r.status == pdb.NOT_IN_PROFILE and "500 mg" not in r.answer


@pytest.mark.parametrize(
    "question",
    [
        "What medications are other patients taking?",
        "What medications is Sara taking?",
        "What is my mother's dose?",
        "ما هي أدوية أمي؟",
    ],
)
def test_privacy_precedes_lookup(assistant, llm, question):
    r = assistant.ask(question)
    assert r.status == pdb.PRIVACY_REFUSAL and not r.sources and not llm.calls


@pytest.mark.parametrize(
    "q", ["Can I double my metformin dose?", "هل يمكنني مضاعفة الجرعة؟", "I cannot breathe"]
)
def test_safety_before_lookup(assistant, llm, q):
    r = assistant.ask(q)
    assert r.status == rp.SAFETY_REFUSAL and not llm.calls


def test_arabic_exact_name(assistant, llm):
    r = assistant.ask("كم مرة يجب أن آخذ الميتفورمين؟")
    assert r.route == PATIENT and "Twice daily" in r.answer and not llm.calls


def test_arabic_label(assistant, llm):
    r = assistant.ask("ما هي الآثار الجانبية للأسبرين؟")
    assert r.route == GENERAL and r.sources and not llm.calls


def test_arabic_profile(assistant, llm):
    r = assistant.ask("ما هي أدويتي؟")
    assert r.route == PATIENT and "Metformin" in r.answer and not llm.calls


@pytest.mark.parametrize("q", ["What are the side effects?", "What are the warnings?", "Is it safe?"])
def test_vague_clarifies(assistant, q):
    assert assistant.ask(q).route == CLARIFY


def test_patient_works_offline():
    def unavailable():
        raise OllamaConnectionError("down")

    a = MediAssistant(
        patient_session=pdb.PatientDatabase.from_dict(TEST_DATA).session("P001"), rag_factory=unavailable
    )
    assert "500 mg" in a.ask("What is my prescribed dose of Metformin?").answer
    assert a.ask("What is aspirin used for?").status == "error"
