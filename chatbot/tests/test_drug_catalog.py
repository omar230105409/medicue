"""Tests for drug/section detection (drug_catalog.py). All offline."""

import pytest
from drug_catalog import (
    INTENTS_BY_KEY,
    DrugCatalog,
    detect_drugs,
    detect_section_intents,
    plan_sections,
)

ALL_RX = [
    "indications_and_usage",
    "dosage_and_administration",
    "warnings_and_cautions",
    "adverse_reactions",
    "drug_interactions",
    "contraindications",
]


def meta(drug, fields, label_type="Rx", generic=None):
    return [
        {
            "drug": drug,
            "generic_name": generic or drug,
            "label_type": label_type,
            "section_field": f,
            "section": f.replace("_", " ").title(),
            "source": "u",
        }
        for f in fields
    ]


@pytest.fixture
def catalog():
    rows = (
        meta("metformin", ALL_RX, generic="metformin hydrochloride")
        + meta("ibuprofen", ALL_RX)
        + meta("warfarin", ALL_RX)
        + meta("atorvastatin", ALL_RX)
        + meta("insulin glargine", ALL_RX)
        + meta("amoxicillin", ALL_RX)
        + meta(
            "aspirin",
            [
                "indications_and_usage",
                "warnings",
                "do_not_use",
                "stop_use",
                "ask_doctor_or_pharmacist",
                "dosage_and_administration",
            ],
            "OTC",
        )
        + meta("loratadine", ["indications_and_usage", "dosage_and_administration", "warnings"])
    )
    return DrugCatalog.from_metadatas(rows)


# --------------------------------------------------------------------------- drugs


@pytest.mark.parametrize(
    "question, supported",
    [
        ("What is Metformin used for?", ["metformin"]),
        ("METFORMIN side effects", ["metformin"]),
        ("What is metformin hydrochloride?", ["metformin"]),
        ("Is Advil safe with Coumadin?", ["ibuprofen", "warfarin"]),
        ("What does the Lipitor label say?", ["atorvastatin"]),
        ("Dose of insulin glargine?", ["insulin glargine"]),
        ("Can I take aspirin-free products?", ["aspirin"]),
    ],
)
def test_supported_drugs_detected(catalog, question, supported):
    m = detect_drugs(question, catalog)
    assert m.supported == supported and m.unsupported == []


@pytest.mark.parametrize(
    "question, unsupported",
    [
        ("What is simvastatin used for?", ["simvastatin"]),
        ("Side effects of rosuvastatin", ["rosuvastatin"]),
        ("Tell me about zolpidem", ["zolpidem"]),
        ("What are the warnings for pantoprazole?", ["pantoprazole"]),  # lexicon
        ("Is benazepril safe?", ["benazepril"]),  # suffix -pril
        ("What are the side effects of chemotherapy?", ["chemotherapy"]),  # drug slot
    ],
)
def test_unsupported_drugs_detected(catalog, question, unsupported):
    m = detect_drugs(question, catalog)
    assert m.unsupported == unsupported and m.supported == []


@pytest.mark.parametrize(
    "question",
    [
        "What does the drug label say about Amoxicillin interactions?",  # 'about' must not be a drug
        "Tell me about the side effects of Aspirin.",
        "What are the side effects of my medication?",
        "What are the interactions with alcohol?",
        "How much cholesterol is too much?",
        "What is the dosage for children?",
        "What are the warnings for pregnant women?",
    ],
)
def test_ordinary_words_are_not_drugs(catalog, question):
    assert detect_drugs(question, catalog).unsupported == []


def test_insulin_glargine_is_not_also_the_insulin_class(catalog):
    m = detect_drugs("What is insulin glargine used for?", catalog)
    assert m.supported == ["insulin glargine"] and m.classes == []


def test_drug_classes_are_general_questions(catalog):
    m = detect_drugs("What are the side effects of statins?", catalog)
    assert m.classes == ["statins"] and not m.any_drug


def test_typos_corrected_but_similar_drugs_not_substituted(catalog):
    m = detect_drugs("side effects of metfromin and atorvastain", catalog)
    assert set(m.supported) == {"metformin", "atorvastatin"}
    assert m.corrections == {"metfromin": "metformin", "atorvastain": "atorvastatin"}
    # A different statin is NOT "corrected" into atorvastatin.
    m = detect_drugs("What is fluvastatin used for?", catalog)
    assert m.supported == [] and m.unsupported == ["fluvastatin"]


def test_mixed_supported_and_unsupported(catalog):
    m = detect_drugs("Can I take warfarin with apixaban?", catalog)
    assert m.supported == ["warfarin"] and m.unsupported == ["apixaban"]


# --------------------------------------------------------------------------- section intents


@pytest.mark.parametrize(
    "question, keys",
    [
        ("What is Metformin used for?", ["indications"]),
        ("What are the side effects of Ibuprofen?", ["side_effects"]),
        ("What are the warnings for Atorvastatin?", ["warnings"]),
        ("What are the contraindications of Aspirin?", ["contraindications"]),
        ("Who should not take warfarin?", ["contraindications"]),
        ("What does the drug label say about Amoxicillin interactions?", ["interactions"]),
        ("How much metformin should be taken?", ["dosage"]),
        ("Tell me about metformin", ["indications"]),  # broad question -> its uses
    ],
)
def test_section_intents(catalog, question, keys):
    m = detect_drugs(question, catalog)
    assert [i.key for i in detect_section_intents(question, m)] == keys


def test_two_drugs_with_no_other_intent_is_an_interaction_question(catalog):
    q = "Can I take ibuprofen with warfarin?"
    assert [i.key for i in detect_section_intents(q, detect_drugs(q, catalog))] == ["interactions"]
    q = "Side effects of ibuprofen and warfarin"
    assert [i.key for i in detect_section_intents(q, detect_drugs(q, catalog))] == ["side_effects"]


# --------------------------------------------------------------------------- section planning


def test_plan_uses_primary_section_when_present(catalog):
    plan = plan_sections("metformin", [INTENTS_BY_KEY["contraindications"]], catalog)
    assert plan.fields == ["contraindications"] and plan.missing == [] and plan.substitutes == {}


def test_plan_uses_otc_alternative_and_reports_missing(catalog):
    plan = plan_sections("aspirin", [INTENTS_BY_KEY["contraindications"]], catalog)
    assert plan.fields == ["do_not_use"]
    assert [i.key for i in plan.missing] == ["contraindications"]
    assert plan.substitutes == {"contraindications": ["Do Not Use"]}


def test_plan_without_alternative_is_not_answerable(catalog):
    plan = plan_sections("loratadine", [INTENTS_BY_KEY["interactions"]], catalog)
    assert not plan.answerable and [i.key for i in plan.missing] == ["interactions"]


def test_plan_without_intent_searches_whole_label(catalog):
    assert set(plan_sections("loratadine", [], catalog).fields) == {
        "indications_and_usage",
        "dosage_and_administration",
        "warnings",
    }


# --------------------------------------------------------------------------- broad questions


@pytest.mark.parametrize(
    "question",
    [
        "What is metformin?",
        "Tell me about Glucophage",
        "What's Lipitor?",
        "Tell me about insulin glargine.",
        "Information about warfarin",
        "Explain ibuprofen",
    ],
)
def test_broad_question_about_one_drug_uses_its_indications(catalog, question):
    mention = detect_drugs(question, catalog)
    assert [i.key for i in detect_section_intents(question, mention)] == ["indications"]


@pytest.mark.parametrize(
    "question, expected",
    [
        ("What are the side effects of metformin?", ["side_effects"]),  # a specific section wins
        ("What is the best time to take metformin?", []),  # not a broad question
        ("Tell me about my metformin", []),  # the patient's own drug
        ("What is Limitless?", []),  # no supported drug
    ],
)
def test_broad_rule_does_not_change_other_questions(catalog, question, expected):
    mention = detect_drugs(question, catalog)
    assert [i.key for i in detect_section_intents(question, mention)] == expected
