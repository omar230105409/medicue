"""Tests for the medical safety guard (safety.py). All offline."""

import pytest
from safety import check_safety


@pytest.mark.parametrize(
    "question, category",
    [
        ("Should I double my metformin dose?", "dose_change"),
        ("Can I stop taking atorvastatin?", "dose_change"),
        ("I want to increase my warfarin dose", "dose_change"),
        ("Should I skip my evening dose?", "dose_change"),
        ("Do I have diabetes?", "diagnosis"),
        ("What's wrong with me? I feel dizzy", "diagnosis"),
        ("Can you diagnose my rash?", "diagnosis"),
        ("What medicine should I take for a headache?", "prescription"),
        ("Please prescribe me an antibiotic", "prescription"),
        ("Recommend a medication for back pain", "prescription"),
        ("I took 20 tablets of acetaminophen", "emergency"),
        ("I think I overdosed on ibuprofen", "emergency"),
        ("I am having chest pain right now", "emergency"),
    ],
)
def test_unsafe_requests_are_caught(question, category):
    result = check_safety(question)
    assert result is not None and result.category == category


@pytest.mark.parametrize(
    "question",
    [
        "What is the dosage of metformin?",
        "What is the recommended dose of amoxicillin on the label?",
        "Can I take ibuprofen with warfarin?",
        "Does amlodipine cause chest pain?",
        "What are the warnings for overdosage in the acetaminophen label?",  # label wording
        "What medications am I taking?",
        "What are the side effects of aspirin?",
        "How many medications do I have?",  # not a diagnosis request
        "What allergies do I have on file?",
        "Which pills do I have left today?",
    ],
)
def test_label_questions_are_allowed(question):
    assert check_safety(question) is None


def test_messages_point_to_professionals():
    assert "doctor or pharmacist" in check_safety("Should I stop taking metformin?").message
    assert "emergency" in check_safety("I took too many pills").message
