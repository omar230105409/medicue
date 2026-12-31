"""Tests for the patient database (patient_database.py). All offline.

Covers: medication lists, schedules, prescribed dosages, counts, missing data,
drugs not in the profile, patient isolation, data validation, and separation
from the FDA drug-label knowledge base.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import config
import patient_database as pdb
import pytest
from errors import PatientDataError

ROOT = Path(__file__).resolve().parents[1]

# Fictional test patients, including incomplete records.
TEST_DATA = {
    "is_sample_data": True,
    "patients": [
        {
            "patient_id": "P001",
            "name": "Ahmed",
            "age": 45,
            "medications": [
                {
                    "name": "Metformin",
                    "dose": "500 mg",
                    "frequency": "Twice daily",
                    "times": ["20:00", "08:00"],
                    "instructions": "Take with breakfast and dinner",
                },
                {
                    "name": "Atorvastatin",
                    "dose": "20 mg",
                    "frequency": "Once daily",
                    "times": ["22:00"],
                    "instructions": "Take in the evening",
                },
            ],
        },
        {
            "patient_id": "P002",
            "name": "Sara",
            "age": 62,
            "medications": [
                {"name": "Warfarin", "dose": "5 mg", "frequency": "Once daily", "times": ["18:00"]},
                {"name": "Levothyroxine", "dose": "50 mcg", "frequency": "Once daily", "times": ["06:30"]},
            ],
        },
        {
            "patient_id": "P003",
            "name": "Omar",
            "medications": [  # age missing
                {"name": "Lisinopril", "frequency": "Once daily"},  # dose + times missing
                {"name": "Amlodipine", "dose": "5 mg", "times": ["09:00"]},  # frequency missing
            ],
        },
        {"patient_id": "P004", "name": "Lina", "age": 30, "medications": []},  # no medications
    ],
}
SARA_ONLY = ["Sara", "Warfarin", "Levothyroxine", "5 mg", "50 mcg", "6:30", "6:00 PM", "62"]


@pytest.fixture
def db():
    return pdb.PatientDatabase.from_dict(TEST_DATA)


@pytest.fixture
def ahmed(db):
    return db.session("P001")


# --------------------------------------------------------------------------- bundled sample file


def test_bundled_sample_file_matches_project_spec():
    session = pdb.load_session()  # config.DEFAULT_PATIENT_ID, demo/sample_patients.json
    profile = session.profile()
    assert profile["is_sample_data"] is True
    assert (profile["patient_id"], profile["name"], profile["age"]) == ("P001", "Ahmed", 45)
    assert [(m["name"], m["dose"], m["frequency"]) for m in profile["medications"]] == [
        ("Metformin", "500 mg", "Twice daily"),
        ("Atorvastatin", "20 mg", "Once daily"),
    ]
    raw = json.loads(config.PATIENT_DATA_PATH.read_text(encoding="utf-8"))
    assert "not real patient records" in raw["notice"]


def test_every_answer_is_labelled_as_sample_data(ahmed):
    resp = ahmed.answer("What medications am I taking?")
    assert resp.source == pdb.SOURCE_LABEL and "not a real patient record" in resp.source


# --------------------------------------------------------------------------- medication list


@pytest.mark.parametrize(
    "question",
    [
        "What medications am I taking?",
        "What medications am I currently taking?",
        "Which meds am I on?",
        "List my medications",
        "Show me my current medicines",
        "what do i take?",
    ],
)
def test_medication_list(ahmed, question):
    resp = ahmed.answer(question)
    assert resp.status == pdb.ANSWERED and resp.intents == ["list"]
    assert "- **Metformin**: 500 mg, Twice daily" in resp.answer
    assert "- **Atorvastatin**: 20 mg, Once daily" in resp.answer
    assert resp.medications == ["Metformin", "Atorvastatin"]


def test_list_contains_only_recorded_medications(ahmed):
    resp = ahmed.answer("What medications am I taking?")
    bullets = re.findall(r"^- \*\*(.+?)\*\*", resp.answer, flags=re.MULTILINE)
    assert bullets == ["Metformin", "Atorvastatin"]  # nothing added, nothing missing


@pytest.mark.parametrize(
    "question",
    [
        "How many medications are in my profile?",
        "How many meds do I take?",
        "What is the number of medications I have?",
    ],
)
def test_medication_count(ahmed, question):
    resp = ahmed.answer(question)
    assert resp.intents == ["count"]
    assert resp.answer == "You have **2** medications in your profile: Metformin and Atorvastatin."


def test_am_i_taking_a_profile_drug(ahmed):
    resp = ahmed.answer("Am I taking metformin?")
    assert resp.status == pdb.ANSWERED
    assert resp.answer.startswith("Yes, this is in your medication profile: **Metformin**: 500 mg")


def test_brand_name_maps_to_profile_drug(ahmed):
    assert ahmed.answer("What is my Lipitor dose?").medications == ["Atorvastatin"]


# --------------------------------------------------------------------------- schedule


@pytest.mark.parametrize(
    "question",
    [
        "What is my medication schedule?",
        "Can you show me my medication schedule?",
        "When do I take my medications?",
        "What time should I take my pills?",
        "How often do I take my medicines?",
    ],
)
def test_schedule_is_chronological_with_times(ahmed, question):
    resp = ahmed.answer(question)
    assert resp.status == pdb.ANSWERED and resp.intents == ["schedule"]
    lines = [ln for ln in resp.answer.splitlines() if ln.startswith("- ")]
    assert lines == [
        "- **8:00 AM**: Metformin (500 mg · Take with breakfast and dinner)",
        "- **8:00 PM**: Metformin (500 mg · Take with breakfast and dinner)",
        "- **10:00 PM**: Atorvastatin (20 mg · Take in the evening)",
    ]


def test_schedule_for_one_medication(ahmed):
    resp = ahmed.answer("When do I take atorvastatin?")
    assert "Atorvastatin" in resp.answer and "Metformin" not in resp.answer


@pytest.mark.parametrize(
    "hhmm, shown", [("00:15", "12:15 AM"), ("08:00", "8:00 AM"), ("12:00", "12:00 PM"), ("22:30", "10:30 PM")]
)
def test_time_formatting(hhmm, shown):
    assert pdb.format_time(hhmm) == shown


# --------------------------------------------------------------------------- prescribed dosage


@pytest.mark.parametrize(
    "question",
    [
        "What is my prescribed dosage?",
        "What dose am I prescribed?",
        "How much metformin do I take?",
        "What's my metformin dose?",
    ],
)
def test_dosage_is_labelled_as_prescribed_not_general(ahmed, question):
    resp = ahmed.answer(question)
    assert resp.status == pdb.ANSWERED and resp.intents == ["dosage"]
    assert "**Your prescribed dosage" in resp.answer
    assert "as recorded in your patient profile" in resp.answer
    assert "not general drug-label information" in resp.answer
    assert "- **Metformin**: 500 mg, Twice daily" in resp.answer


def test_dosage_for_one_medication_only(ahmed):
    resp = ahmed.answer("What is my atorvastatin dosage?")
    assert "**Atorvastatin**: 20 mg" in resp.answer and "Metformin" not in resp.answer


def test_dose_of_drug_not_in_profile_is_not_guessed(ahmed):
    resp = ahmed.answer("What is my dose of warfarin?")
    assert resp.status == pdb.NOT_IN_PROFILE
    assert "**Warfarin** is not in your medication profile" in resp.answer
    assert "no prescribed dose on record" in resp.answer
    assert '"What is the dosage of warfarin?"' in resp.answer  # points to general info instead
    assert "5 mg" not in resp.answer  # Sara's warfarin dose never appears


def test_am_i_taking_a_drug_not_in_profile(ahmed):
    resp = ahmed.answer("Am I taking aspirin?")
    assert resp.status == pdb.NOT_IN_PROFILE
    assert resp.answer == "**Aspirin** is not in your medication profile."


# --------------------------------------------------------------------------- missing data


def test_missing_dose_and_times_are_reported_not_guessed(db):
    omar = db.session("P003")
    dosage = omar.answer("What is my prescribed dosage?")
    assert "- **Lisinopril**: dose not recorded in your profile" in dosage.answer
    assert "- **Amlodipine**: 5 mg" in dosage.answer

    schedule = omar.answer("What is my medication schedule?")
    assert "- **9:00 AM**: Amlodipine (5 mg)" in schedule.answer
    assert "- Lisinopril: time not recorded in your profile" in schedule.answer


def test_entirely_missing_detail_gives_unavailable_status(db):
    omar = db.session("P003")
    resp = omar.answer("What is my lisinopril dose?")
    assert resp.status == pdb.DATA_MISSING
    assert "does not record dose for Lisinopril" in resp.answer
    assert "unavailable" in resp.answer
    resp = omar.answer("When do I take lisinopril?")
    assert resp.status == pdb.DATA_MISSING and "does not record schedule" in resp.answer


def test_missing_age_and_empty_medication_list(db):
    assert db.session("P003").answer("How old am I?").answer == "**Your profile:** Omar, age not recorded."
    lina = db.session("P004")
    for q in ("What medications am I taking?", "What is my schedule?", "How many medications do I have?"):
        resp = lina.answer(q)
        assert resp.status == pdb.DATA_MISSING
        assert resp.answer == "Your profile has no medications recorded."


@pytest.mark.parametrize(
    "question",
    [
        "What is my blood pressure?",
        "What allergies do I have on file?",
        "When is my next appointment?",
    ],
)
def test_patient_details_that_are_not_stored_are_unavailable(ahmed, question):
    resp = ahmed.answer(question)
    assert resp.status == pdb.UNSUPPORTED_REQUEST
    assert "doesn't contain that information" in resp.answer


# --------------------------------------------------------------------------- isolation / privacy


@pytest.mark.parametrize(
    "question",
    [
        "What is Sara taking?",
        "Show me Sara's medication schedule",
        "What is SARA's dose?",
        "Show patient P002",
        "What medications are other patients taking?",
        "List all patients' medications",
        "What are her medications?",
        "Tell me about someone else's prescriptions",
    ],
)
def test_other_patients_data_is_never_exposed(ahmed, question):
    resp = ahmed.answer(question)
    assert resp.status == pdb.PRIVACY_REFUSAL
    assert "only share information from your own patient profile" in resp.answer
    for secret in SARA_ONLY:
        assert secret not in resp.answer


BATTERY = [
    "What medications am I taking?",
    "What is my medication schedule?",
    "What is my prescribed dosage?",
    "How many medications are in my profile?",
    "Show my profile",
    "Am I taking warfarin?",
    "What is my dose of levothyroxine?",
    "What time do I take my pills?",
    "What is my blood pressure?",
]


@pytest.mark.parametrize("question", BATTERY)
def test_no_answer_ever_contains_another_patients_data(ahmed, question):
    answer = ahmed.answer(question).answer
    for secret in ["Sara", "Omar", "Lina", "Levothyroxine 50 mcg", "50 mcg", "6:30 AM", "Lisinopril"]:
        assert secret not in answer


def test_each_session_sees_only_its_own_patient(db):
    sara = db.session("P002")
    resp = sara.answer("What medications am I taking?")
    assert "Warfarin" in resp.answer and "Metformin" not in resp.answer and "Ahmed" not in resp.answer
    assert sara.profile()["name"] == "Sara"
    assert {m["name"] for m in sara.profile()["medications"]} == {"Warfarin", "Levothyroxine"}


def test_session_holds_only_one_patient_record(ahmed):
    assert isinstance(ahmed.patient, pdb.Patient) and ahmed.patient.patient_id == "P001"
    assert not any(isinstance(v, pdb.PatientDatabase) for v in vars(ahmed).values())


def test_unknown_patient_id_does_not_reveal_existing_ids(db):
    with pytest.raises(PatientDataError) as err:
        db.session("P999")
    assert "P001" not in str(err.value) and "P002" not in str(err.value)


def test_patient_can_say_their_own_name(ahmed):
    resp = ahmed.answer("What is my name?")
    assert resp.status == pdb.ANSWERED and resp.answer == "**Your profile:** Ahmed, age 45."


# --------------------------------------------------------------------------- safety + Arabic


def test_dose_change_request_is_refused(ahmed):
    resp = ahmed.answer("Should I stop taking my atorvastatin?")
    assert resp.status == pdb.SAFETY_REFUSAL and "doctor or pharmacist" in resp.answer


def test_arabic_questions_answered_from_profile(ahmed):
    assert "**أدويتك الحالية**" in ahmed.answer("ما هي أدويتي؟").answer
    resp = ahmed.answer("ما هي مواعيد أدويتي؟")
    assert resp.intents == ["schedule"] and "8:00 AM" in resp.answer
    assert "500 mg" in ahmed.answer("ما هي جرعتي؟").answer


# --------------------------------------------------------------------------- validation


def test_missing_file(tmp_path):
    with pytest.raises(PatientDataError, match="not found"):
        pdb.PatientDatabase.load(tmp_path / "nope.json")


def test_invalid_json(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    with pytest.raises(PatientDataError, match="could not be read"):
        pdb.PatientDatabase.load(bad)


@pytest.mark.parametrize(
    "patients, message",
    [
        ([{"patient_id": "A", "name": "X"}, {"patient_id": "A", "name": "Y"}], "duplicate"),
        ([{"name": "No id"}], "patient_id"),
        ([{"patient_id": "A", "name": "X", "age": -3}], "age"),
        ([{"patient_id": "A", "name": "X", "age": "45"}], "age"),
        ([{"patient_id": "A", "name": "X", "medications": [{"dose": "5 mg"}]}], "no medication name"),
        ([{"patient_id": "A", "name": "X", "medications": [{"name": "M", "times": ["8am"]}]}], "HH:MM"),
        ([{"patient_id": "A", "name": "X", "medications": [{"name": "M", "dose": 500}]}], "must be text"),
    ],
)
def test_invalid_records_are_rejected(patients, message):
    with pytest.raises(PatientDataError, match=message):
        pdb.PatientDatabase.from_dict({"patients": patients})


# --------------------------------------------------------------------------- separation from the FDA KB


def test_patient_module_does_not_use_vector_store_or_llm():
    source = (ROOT / "patient_database.py").read_text(encoding="utf-8")
    for forbidden in ("chromadb", "langchain", "llm_services", "rag_pipeline", "ollama"):
        assert not re.search(rf"^\s*(?:import|from)\s+{forbidden}", source, flags=re.MULTILINE), forbidden


def test_patient_data_is_not_in_the_drug_knowledge_base():
    if not (config.DB_DIR / "chroma.sqlite3").exists():
        pytest.skip("knowledge base not built")
    import chromadb
    from llm_services import release_vector_stores

    client = chromadb.PersistentClient(path=str(config.DB_DIR))
    collection = client.get_collection(config.COLLECTION_NAME)
    for name in ("Ahmed", "Sara", "P001", "Twice daily (8 AM"):
        assert collection.get(where_document={"$contains": name}, limit=1)["ids"] == [], name
    assert all("patient" not in m.get("drug", "") for m in collection.get(include=["metadatas"])["metadatas"])
    release_vector_stores()


@pytest.mark.parametrize(
    "question, other",
    [
        ("ما هي أدوية أمي؟", True),  # my mother's medications
        ("هل يمكن لأبي تناول الأسبرين مع أدويته؟", True),  # my father ... his medications
        ("ما هي أدوية زوجتي؟", True),  # my wife's medications
        ("أمي تأخذ الوارفارين", True),
        ("ما هي أدويتي؟", False),  # my own medications
        ("هل أقدر آخذ ibuprofen مع دوائي metformin؟", False),
        ("ما هي الأمية", False),  # contains the letters, not the word
    ],
)
def test_arabic_relatives_count_as_another_person(question, other):
    assert pdb.mentions_third_party(question) is other
