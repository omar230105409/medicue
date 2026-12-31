"""Presentation must preserve source meaning and make full text available."""

from clear_presentation import build_clear_preview, join_chunks


def view(topic, text):
    return build_clear_preview(topic, [("Section", text)], "test medicine", lambda s: s)


def test_common_and_serious_reactions():
    text = (
        "The following serious adverse reactions are described below and elsewhere in the labeling: "
        "Cardiovascular Conditions [see Warnings and Precautions ( 5.2 )] "
        "Neurological Conditions: Seizures [see Warnings and Precautions ( 5.7 )] "
        "Most common adverse reactions in clinical studies of donepezil hydrochloride are nausea, diarrhea, "
        "insomnia, vomiting, muscle cramps, fatigue, and anorexia ( 6.1 )."
    )
    result = view("effects", text)
    assert "trouble sleeping" in result and "loss of appetite" in result
    assert "Seizures" in result and "Serious reactions" in result
    assert len(result) < 650


def test_uses_preserves_population_and_conditions():
    text = (
        "Metformin hydrochloride tablets are indicated as an adjunct to diet and exercise "
        "to improve glycemic control in adults and pediatric patients 10 years of age and older with type 2 "
        "diabetes mellitus."
    )
    r = view("uses", text)
    assert "aged 10 and older" in r and "diet and exercise" in r and "type 2 diabetes" in r


def test_mechanism_does_not_repeat_clinical_pharmacology():
    text = (
        "It reduces the production of uric acid by inhibiting the biochemical reactions immediately "
        "preceding its formation. "
        "It is an inhibitor of xanthine oxidase, the enzyme responsible for the conversion of hypoxanthine "
        "to xanthine and of xanthine to uric acid, the end product of purine metabolism in humans."
    )
    r = build_clear_preview(
        "mechanism",
        [("Mechanism Of Action", text), ("Clinical Pharmacology", text + " unrelated PK details")],
        "allopurinol",
        lambda s: s,
    )
    assert "uric acid" in r and "blocks xanthine oxidase" in r and "unrelated PK" not in r


def test_negations_are_not_inverted():
    text = "This medicine is not recommended in patients with severe kidney disease."
    r = view("uses", text)
    assert "not recommended" in r or "Read source details" in r
    assert "is recommended" not in r


def test_chunk_overlap_only_if_literal():
    assert (
        join_chunks(["first and shared literal phrase", "shared literal phrase and second"])
        == "first and shared literal phrase and second"
    )
    assert (
        join_chunks(["first complete.", "Unrelated next part."]) == "first complete.\n\nUnrelated next part."
    )
