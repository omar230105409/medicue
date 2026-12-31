"""Optional real-service smoke tests; separate from deterministic offline tests."""

import pytest
from medical_assistant import MediAssistant
from patient_database import load_session
from rag_pipeline import ANSWERED


@pytest.mark.ollama
def test_real_local_label_and_patient_record():
    assistant = MediAssistant(patient_session=load_session())
    assert assistant.ask("What is my medication schedule?").status == ANSWERED
    r = assistant.ask("What is metformin used for?")
    assert r.status == ANSWERED and r.sources and r.preview


@pytest.mark.ollama
@pytest.mark.network
def test_real_verified_label_or_local_cache():
    r = MediAssistant().ask("What is apixaban used for?")
    assert r.status == ANSWERED and r.sources and r.preview
