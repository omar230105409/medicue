import pytest
from backend_api import answer_for_session
from demo.demo_api import create_demo_app
from patient_database import PatientDatabase
from test_patient_database import TEST_DATA


def test_request_scoped_patient_records_are_isolated():
    db = PatientDatabase.from_dict(TEST_DATA)
    a = answer_for_session("What is my prescribed dose of Metformin?", session=db.session("P001"))
    b = answer_for_session("What is my prescribed dose of Metformin?", session=db.session("P002"))
    assert a["status"] == "answered" and "500 mg" in a["answer"]
    assert b["status"] == "not_in_profile" and "500 mg" not in b["answer"]
    assert "details" in a and "sources" in a


def test_api_cannot_accept_untrusted_patient_id_as_session():
    with pytest.raises(TypeError):
        answer_for_session("What medications am I taking?", session="P001")


def test_demo_rejects_patient_id_in_request():
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    with TestClient(create_demo_app()) as client:
        assert client.get("/health").json()["mode"] == "fictional_demo"
        r = client.post("/chat", json={"question": "What is my medication schedule?", "patient_id": "P002"})
        assert r.status_code == 422


def test_demo_chat_uses_fictional_profile():
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    with TestClient(create_demo_app()) as client:
        r = client.post("/chat", json={"question": "What is my prescribed dose of Metformin?"})
        assert r.status_code == 200 and r.json()["status"] == "answered"
        assert "fictional" in r.json()["answer"] and "500 mg" in r.json()["answer"]


# Optional clinical record fields: display only, not diagnosis or advice.
def clinical_session(**fields):
    record = {
        "patient_id": "T1",
        "name": "Example",
        "medications": [{"name": "Metformin", "reason": "Reason entered in the record"}],
        **fields,
    }
    return PatientDatabase.from_dict({"is_sample_data": False, "patients": [record]}).session("T1")


@pytest.mark.parametrize(
    "question,field",
    [
        ("What medical conditions do I have?", "medical_conditions"),
        ("Show my medical history", "medical_history"),
        ("What am I allergic to?", "allergies"),
        ("ما هي حساسيتي؟", "allergies"),
        ("ما هو تاريخي المرضي؟", "medical_history"),
        ("ما هي أمراضي؟", "medical_conditions"),
    ],
)
def test_clinical_fields_return_only_requested_record(question, field):
    session = clinical_session(
        medical_conditions=["Condition A"], medical_history=["History B"], allergies=["Allergy C"]
    )
    expected = {"medical_conditions": "Condition A", "medical_history": "History B", "allergies": "Allergy C"}
    r = answer_for_session(question, session=session)
    assert r["status"] == "answered" and r["used_patient_db"]
    assert expected[field] in r["answer"]
    assert all(v not in r["answer"] for k, v in expected.items() if k != field)
    assert not r["used_knowledge_base"] and not r["sources"]


@pytest.mark.parametrize("value", [None, []])
def test_missing_or_empty_allergies_do_not_mean_safe(value):
    r = answer_for_session("What are my allergies?", session=clinical_session(allergies=value))
    assert r["status"] == "data_missing"
    assert not r["used_knowledge_base"]
    assert "no allergies" not in r["answer"].lower()


@pytest.mark.parametrize("value", ["not a list", [42], [""], [None], [{}]])
def test_invalid_clinical_fields_rejected(value):
    from errors import PatientDataError

    with pytest.raises(PatientDataError):
        clinical_session(medical_conditions=value)


def test_reason_is_recorded_not_inferred_or_sent_to_api():
    r = answer_for_session("Why am I taking Metformin?", session=clinical_session())
    assert r["status"] == "answered" and "Reason entered in the record" in r["answer"]
    assert not r["used_knowledge_base"] and not r["sources"]
    assert "patient-reported" in r["answer"]


def test_clinical_records_isolated_across_requests():
    for name in ("First", "Second"):
        r = answer_for_session(
            "What is my medical history?", session=clinical_session(medical_history=[name])
        )
        assert name in r["answer"]
        assert ("Second" if name == "First" else "First") not in r["answer"]


def test_other_person_health_details_not_disclosed():
    r = answer_for_session(
        "What are my mother's allergies?", session=clinical_session(allergies=["Private entry"])
    )
    assert r["status"] == "privacy_refusal" and "Private entry" not in r["answer"]


def test_record_entries_render_as_text():
    r = answer_for_session(
        "What is my medical history?",
        session=clinical_session(medical_history=["[link](https://example.com)"]),
    )
    assert "\\[link\\]" in r["answer"]
