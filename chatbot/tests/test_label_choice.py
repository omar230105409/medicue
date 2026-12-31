"""Which stored or online label answers for a medicine."""

import config
import smart_answers
from label_store import LabelStore


def test_store_reads_every_medicine_and_its_text():
    store = LabelStore()
    assert "metformin" in store.catalog.drugs
    rows = store.get(where={"drug": "metformin"})
    assert rows["documents"] and len(rows["documents"]) == len(rows["metadatas"])
    assert all(doc.startswith("Drug: metformin") for doc in rows["documents"])


def test_labels_of_other_forms_are_not_used():
    # Stored as an injection, eye drops or a product with several ingredients.
    for name in ("melatonin", "ciprofloxacin", "cetirizine", "furosemide"):
        local = smart_answers.local_sections(LabelStore(), name, "uses")
        assert local is None or local[1] not in config.EXCLUDED_LABELS


def test_label_stored_under_two_names_is_still_one_label():
    assert smart_answers.local_sections(LabelStore(), "atorvastatin", "uses") is not None


def test_oral_products_are_preferred():
    oral, injection = {"openfda": {"route": ["ORAL"]}}, {"openfda": {"route": ["INTRAVENOUS"]}}
    assert smart_answers._swallowed([injection, oral]) == [oral]
    assert smart_answers._swallowed([injection]) == [injection]


def test_melatonin_has_no_reliable_label():
    answer = smart_answers.general_answer(None, "What is melatonin used for?")
    assert "won't guess" in answer.answer and answer.sources == []
