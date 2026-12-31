"""Names as they are written in MediCue: Egyptian brands, strengths, Arabic spellings."""

import medicine_names as names
import pytest
from patient_database import PatientDatabase


def session(*medications):
    record = {"patient_id": "u1", "name": "Mona", "medications": list(medications)}
    return PatientDatabase.from_dict({"is_sample_data": False, "patients": [record]}).session("u1")


GLUCOPHAGE = {"name": "Glucophage 500 mg", "dose": "1 tablet", "times": ["08:00", "20:00"]}
CONCOR = {"name": "Concor 5 mg", "dose": "1 tablet", "times": ["08:00"]}


@pytest.mark.parametrize(
    "written, plain",
    [
        ("Glucophage 500 mg", "glucophage"),
        ("Galvus Met 50/1000 mg", "galvus met"),
        ("Diamicron MR 60 mg", "diamicron mr"),
        ("Eltroxin 100 mcg tablets", "eltroxin"),
        ("Glucophage 500", "glucophage"),
        ("Panadol Extra", "panadol extra"),
        ("كونكور ٥ مجم", "كونكور"),
    ],
)
def test_strength_and_form_are_not_part_of_the_name(written, plain):
    assert names.plain_name(written) == plain


def test_every_catalogue_brand_leads_to_its_ingredient():
    items = names.catalog_items()
    assert len(items) == 33
    for item in items:
        assert names.ingredient(f"{item['name']} {item['strength']}") == names.ingredient(
            item["generic_name"]
        )


@pytest.mark.parametrize(
    "question, generic",
    [
        ("side effects of glucophage", "metformin"),
        ("What is acetaminophen?", "paracetamol"),
        ("البنادول بيعمل ايه؟", "paracetamol"),
        ("متى آخذ الميتفورمين؟", "metformin"),
        ("What is Panadol Extra?", "paracetamol + caffeine"),
        ("is lipitor strong", "atorvastatin"),
    ],
)
def test_medicine_is_found_in_a_question(question, generic):
    assert [m.generic for m in names.find_medicines(question)] == [generic]


def test_question_about_the_ingredient_finds_the_recorded_brand():
    (found,) = names.find_medicines("when do I take metformin", ["Glucophage 500 mg", "Concor 5 mg"])
    assert found.recorded == ("Glucophage 500 mg",)


def test_misspelled_name_is_offered_not_used():
    assert names.find_medicines("what is glucofage") == []
    assert names.close_match("glucofage") == "Glucophage"
    assert names.close_match("zzzzzz") is None


def test_missing_catalogue_file_is_not_fatal(tmp_path):
    assert names.catalog_items(tmp_path / "none.json") == []


# ------------------------------------------------------------------ the patient record


def test_two_medicines_at_the_same_time_do_not_crash_the_schedule():
    answer = session(GLUCOPHAGE, CONCOR).answer("What is my medication schedule?").answer
    assert "Glucophage 500 mg" in answer and "Concor 5 mg" in answer


def test_brand_without_its_strength_matches_the_record():
    result = session(GLUCOPHAGE, CONCOR).answer("When do I take my Glucophage?")
    assert result.medications == ["Glucophage 500 mg"]


def test_ingredient_matches_the_recorded_brand():
    result = session(GLUCOPHAGE, CONCOR).answer("When do I take my metformin?")
    assert result.medications == ["Glucophage 500 mg"]


@pytest.mark.parametrize("question", ["How many pills are left?", "How many pills are left in my bottle?"])
def test_pills_left_is_not_answered_with_the_number_of_medicines(question):
    result = session(GLUCOPHAGE, CONCOR).answer(question)
    assert result.status == "unsupported_request"
    assert "**2**" not in result.answer
