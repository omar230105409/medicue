"""Tests for question routing (question_router.py). All offline, no model calls.

Each route is tested with several ways of asking the same thing, plus the
mixed and ambiguous cases.
"""

import pytest
from question_router import (
    CLARIFY,
    GENERAL,
    INTERACTION,
    LABEL_INFO,
    MIXED,
    PATIENT,
    PRESCRIBED_VS_LABEL,
    QuestionRouter,
    route_label,
)


@pytest.fixture(scope="module")
def router():
    return QuestionRouter()  # drug names from config (no knowledge base needed)


def check(router, question, route, mode=None):
    decision = router.route(question)
    assert (decision.route, decision.mode) == (route, mode), f"{question!r}: {decision.reason}"
    return decision


# --------------------------------------------------------------------------- general (RAG)


@pytest.mark.parametrize(
    "question",
    [
        "What is Metformin used for?",
        "what's metformin for",
        "Tell me about the side effects of Aspirin.",
        "What are the side effects of Ibuprofen?",
        "Ibuprofen side effects?",
        "What are the warnings for Atorvastatin?",
        "What are the contraindications of Aspirin?",
        "What does the drug label say about Amoxicillin interactions?",
        "What is the dose of metformin?",
        "What is the usual dose of metformin for adults?",
        "metformin dose",
        "Which medicine treats hypothyroidism?",
        "What are the side effects of statins?",
        "What is simvastatin used for?",  # unsupported drug: RAG refuses it
        "I want to know the side effects of warfarin",  # first person, but a label question
        "My head hurts, what is ibuprofen used for?",  # 'my head' is not a medication
        "What is the capital of France?",  # off topic: RAG says not found
    ],
)
def test_general_questions_go_to_the_knowledge_base(router, question):
    check(router, question, GENERAL)


def test_named_pair_without_my_is_general_and_not_assumed_prescribed(router):
    d = check(router, "Can I take ibuprofen with warfarin?", GENERAL)
    assert d.patient_refs == [] and d.drugs == ["ibuprofen", "warfarin"]


def test_relatives_are_never_answered_from_the_patient_profile(router):
    check(router, "My mother takes warfarin, what are its side effects?", GENERAL)
    check(router, "What medications is my mother taking?", PATIENT)  # patient module refuses (privacy)


# --------------------------------------------------------------------------- patient database


@pytest.mark.parametrize(
    "question",
    [
        # medication list
        "What medications am I taking?",
        "What medications am I currently taking?",
        "Which meds am I on?",
        "List my medications",
        "what do i take?",
        # schedule
        "What is my medication schedule?",
        "Can you show me my medication schedule?",
        "When do I take my pills?",
        "What time should I take my medicines?",
        # dosage
        "What is my prescribed dosage?",
        "What is my metformin dose?",
        "How much metformin do I take?",
        "What dose of atorvastatin am I prescribed?",
        # count / profile
        "How many medications are in my profile?",
        "How many meds do I take?",
        "How old am I?",
        "Am I taking metformin?",
        # stored-data questions the patient module will say are unavailable
        "What is my blood pressure?",
        # Arabic (original demo)
        "ما هي أدويتي؟",
        "ما هي مواعيد أدويتي؟",
    ],
)
def test_patient_questions_go_to_the_patient_database(router, question):
    check(router, question, PATIENT)


def test_dose_of_unprescribed_drug_goes_to_patient_db_to_be_checked(router):
    d = check(router, "What is my dose of warfarin?", PATIENT)
    assert d.drugs == ["warfarin"]  # the patient module answers "not in your profile"


# --------------------------------------------------------------------------- mixed: interactions


@pytest.mark.parametrize(
    "question, refs, all_meds, new",
    [
        ("Can I take ibuprofen with my metformin?", ["metformin"], False, ["ibuprofen"]),
        ("Is it OK to take Advil with my Lipitor?", ["atorvastatin"], False, ["ibuprofen"]),
        ("Can I take ibuprofen together with my atorvastatin?", ["atorvastatin"], False, ["ibuprofen"]),
        ("Does ibuprofen interact with any of my medications?", [], True, ["ibuprofen"]),
        ("Can I combine aspirin with the pills I'm taking?", [], True, ["aspirin"]),
        ("Do my medications interact with each other?", [], True, []),
        ("Does my metformin interact with my atorvastatin?", ["metformin", "atorvastatin"], False, []),
        ("I take warfarin. Can I take ibuprofen?", ["warfarin"], False, ["ibuprofen"]),
        ("I'm on metformin, is it safe to take aspirin?", ["metformin"], False, ["aspirin"]),
    ],
)
def test_mixed_interaction_questions(router, question, refs, all_meds, new):
    d = check(router, question, MIXED, INTERACTION)
    assert d.patient_refs == refs and d.all_patient_meds == all_meds and d.new_drugs == new


@pytest.mark.parametrize(
    "question",
    [
        "Is ibuprofen safe for me?",
        "Can I take ibuprofen?",
        "Is it safe for me to take aspirin?",
    ],
)
def test_personal_drug_questions_are_checked_against_the_profile(router, question):
    d = check(router, question, MIXED, INTERACTION)
    assert d.patient_refs == []  # nothing assumed; all recorded medications will be checked


# --------------------------------------------------------------------------- mixed: label info


@pytest.mark.parametrize(
    "question, refs, all_meds",
    [
        ("What are the side effects of my medications?", [], True),
        ("What are the warnings for the drugs I take?", [], True),
        ("What are the contraindications of my medicines?", [], True),
        ("What are the side effects of my metformin?", ["metformin"], False),
        ("What does the label say about my atorvastatin?", ["atorvastatin"], False),
    ],
)
def test_mixed_label_info_questions(router, question, refs, all_meds):
    d = check(router, question, MIXED, LABEL_INFO)
    assert d.patient_refs == refs and d.all_patient_meds == all_meds


# --------------------------------------------------------------------------- ambiguous


@pytest.mark.parametrize(
    "question",
    [
        "How often should I take metformin?",
        "How much atorvastatin should I take?",
        "When should I take metformin?",
    ],
)
def test_ambiguous_dose_questions_show_prescription_and_label(router, question):
    check(router, question, MIXED, PRESCRIBED_VS_LABEL)


def test_same_drug_three_ways(router):
    """Regimen vs guidance vs general wording of one dose question."""
    check(router, "How much metformin do I take?", PATIENT)
    check(router, "How much metformin should I take?", MIXED, PRESCRIBED_VS_LABEL)
    check(router, "How much metformin is usually taken?", GENERAL)


@pytest.mark.parametrize("question", ["Is it safe?", "What about that?", "Help", "Is this ok?"])
def test_vague_questions_ask_for_clarification(router, question):
    check(router, question, CLARIFY)


def test_typo_and_brand_names_are_recognised_in_mixed_questions(router):
    d = check(router, "Can I take advil with my metfromin?", MIXED, INTERACTION)
    assert d.patient_refs == ["metformin"] and d.new_drugs == ["ibuprofen"]


def test_router_never_needs_patient_data():
    import inspect

    import question_router

    source = inspect.getsource(question_router)
    assert "PatientDatabase" not in source and "load_session" not in source


# --------------------------------------------------------------------------- answer badges


@pytest.mark.parametrize(
    "route, status, mode, expected",
    [
        (GENERAL, "answered", None, ("general", "📚 FDA drug labels")),
        (GENERAL, "section_missing", None, ("general", "📚 FDA drug labels")),
        (GENERAL, "not_found", None, ("nomatch", "🔍 No match found")),
        (GENERAL, "unsupported_drug", None, ("nomatch", "🔍 No match found")),
        (MIXED, "not_found", INTERACTION, ("mixed", "🔀 Profile + FDA labels · interaction check")),
        (PATIENT, "answered", None, ("patient", "📋 Your patient profile")),
        (GENERAL, "safety_refusal", None, ("safety", "⚠️ Safety notice")),
    ],
)
def test_badge_says_where_the_answer_came_from(route, status, mode, expected):
    assert route_label(route, status, mode) == expected


# --------------------------------------------------------------------------- label topic, no drug named


@pytest.mark.parametrize(
    "question",
    [
        "What are my medical warnings?",
        "What are my warnings?",
        "Any side effects I should know about for my treatment?",
    ],
)
def test_label_topic_with_my_and_no_drug_means_the_patients_medications(router, question):
    check(router, question, MIXED, LABEL_INFO)


@pytest.mark.parametrize(
    "question",
    [
        "What are the warnings?",
        "What are the side effects?",
        "What are its side effects?",
        "What are the contraindications?",
        "Tell me about interactions",
        "side effects?",
    ],
)
def test_label_topic_with_no_drug_asks_which_medication(router, question):
    check(router, question, CLARIFY)


@pytest.mark.parametrize(
    "question",
    [
        "Which drugs cause dizziness?",
        "What medicine treats hypothyroidism?",
        "What are the warnings for statins?",
        "What are the side effects of ibuprofen?",
    ],
)
def test_cross_drug_and_named_questions_still_go_to_the_knowledge_base(router, question):
    check(router, question, GENERAL)


def test_my_symptom_with_a_topic_is_not_treated_as_my_medications(router):
    assert router.route("What are my side effects from my headache?").route != MIXED
