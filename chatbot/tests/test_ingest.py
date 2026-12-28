"""Tests for the OpenFDA ingestion pipeline (ingest_drugs.py).

All tests are offline (mocked HTTP + fake embeddings) except the one marked
`network`, which talks to the real OpenFDA API.
"""

from __future__ import annotations

import json

import config
import ingest_drugs as ing
import pytest
import requests
from errors import IngestionError, OpenFDAError
from langchain_core.embeddings import DeterministicFakeEmbedding
from llm_services import collection_count, open_vector_store, release_vector_stores

LONG = "This medicine may cause effects that are described in detail here. " * 4


# --------------------------------------------------------------------------- helpers


def make_label(
    generic: str, product_type: str = "HUMAN PRESCRIPTION DRUG", set_id: str = "set-1", **sections
) -> dict:
    label = {
        "set_id": set_id,
        "effective_time": "20240101",
        "openfda": {
            "generic_name": [generic],
            "brand_name": [generic.title()],
            "product_type": [product_type],
        },
    }
    label.update({k: [v] for k, v in sections.items()})
    return label


def full_rx_label(generic: str, set_id: str = "rx-1") -> dict:
    return make_label(
        generic,
        set_id=set_id,
        indications_and_usage="1 INDICATIONS AND USAGE " + generic + " is indicated for X. " + LONG,
        dosage_and_administration="2 DOSAGE AND ADMINISTRATION Take as directed. " + LONG,
        warnings_and_cautions="5 WARNINGS AND PRECAUTIONS Lactic acidosis risk. " + LONG,
        adverse_reactions="6 ADVERSE REACTIONS Diarrhea, nausea, vomiting. " + LONG,
        drug_interactions="7 DRUG INTERACTIONS Carbonic anhydrase inhibitors. " + LONG,
        contraindications="4 CONTRAINDICATIONS Severe renal impairment. " + LONG,
    )


class FakeResponse:
    def __init__(self, status: int, payload=None, bad_json: bool = False):
        self.status_code = status
        self._payload = payload
        self._bad_json = bad_json

    def json(self):
        if self._bad_json:
            raise ValueError("not json")
        return self._payload


class FakeSession:
    """Returns queued responses (or raises queued exceptions) in order."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def get(self, url, params=None, timeout=None):
        self.calls.append(params)
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def client_with(*responses) -> ing.OpenFDAClient:
    return ing.OpenFDAClient(session=FakeSession(*responses), sleep=lambda s: None, max_retries=3)


class FakeClient:
    """Stands in for OpenFDAClient.fetch_candidates in pipeline tests."""

    def __init__(self, labels_by_drug: dict, failing: set[str] = frozenset()):
        self.labels_by_drug = labels_by_drug
        self.failing = failing

    def fetch_candidates(self, drug):
        if drug in self.failing:
            raise OpenFDAError("OpenFDA is unavailable after 3 attempts (HTTP 503).")
        return self.labels_by_drug.get(drug, [])


@pytest.fixture
def fake_embeddings():
    return DeterministicFakeEmbedding(size=32)


@pytest.fixture(autouse=True)
def _release_chroma():
    yield
    release_vector_stores()


# --------------------------------------------------------------------------- OpenFDA client / API errors


def test_client_returns_results_on_200():
    client = client_with(FakeResponse(200, {"results": [{"set_id": "a"}]}))
    assert client.search("x") == [{"set_id": "a"}]


def test_client_treats_404_as_no_match():
    assert client_with(FakeResponse(404, {"error": {"code": "NOT_FOUND"}})).search("x") == []


def test_client_retries_rate_limit_then_succeeds():
    client = client_with(FakeResponse(429), FakeResponse(503), FakeResponse(200, {"results": [1]}))
    assert client.search("x") == [1]
    assert len(client.session.calls) == 3


def test_client_raises_after_repeated_server_errors():
    client = client_with(FakeResponse(500), FakeResponse(500), FakeResponse(500))
    with pytest.raises(OpenFDAError, match="after 3 attempts"):
        client.search("x")


def test_client_raises_after_network_failures():
    err = requests.ConnectionError("down")
    with pytest.raises(OpenFDAError, match="network error"):
        client_with(err, err, err).search("x")


def test_client_does_not_retry_client_errors():
    client = client_with(FakeResponse(400))
    with pytest.raises(OpenFDAError, match="HTTP 400"):
        client.search("x")
    assert len(client.session.calls) == 1


def test_client_rejects_invalid_json():
    with pytest.raises(OpenFDAError, match="invalid JSON"):
        client_with(FakeResponse(200, bad_json=True)).search("x")


def test_client_sends_api_key_when_configured():
    session = FakeSession(FakeResponse(200, {"results": []}))
    ing.OpenFDAClient(session=session, api_key="KEY").search("x")
    assert session.calls[0]["api_key"] == "KEY"


def test_fetch_candidates_queries_rx_first_and_deduplicates():
    rx = full_rx_label("ibuprofen", set_id="rx")
    otc = make_label("ibuprofen", "HUMAN OTC DRUG", set_id="otc")
    client = client_with(FakeResponse(200, {"results": [rx]}), FakeResponse(200, {"results": [otc, rx]}))
    found = client.fetch_candidates("ibuprofen")
    assert [label["set_id"] for label in found] == ["rx", "otc"]
    assert "HUMAN PRESCRIPTION DRUG" in client.session.calls[0]["search"]


# --------------------------------------------------------------------------- label selection


def test_select_prefers_single_ingredient_prescription_label():
    otc = make_label("ibuprofen", "HUMAN OTC DRUG", set_id="otc", warnings="Stomach bleeding warning.")
    combo = full_rx_label("ibuprofen and famotidine", set_id="combo")
    rx = full_rx_label("ibuprofen", set_id="rx")
    assert ing.select_best_label([otc, combo, rx], "ibuprofen")["set_id"] == "rx"


def test_select_falls_back_to_otc_single_ingredient_over_combination():
    otc = make_label("aspirin", "HUMAN OTC DRUG", set_id="otc", warnings="Reye's syndrome.")
    combo = full_rx_label("butalbital, aspirin, and caffeine", set_id="combo")
    assert ing.select_best_label([combo, otc], "aspirin")["set_id"] == "otc"


def test_select_returns_none_when_no_label_names_the_drug():
    assert ing.select_best_label([full_rx_label("metformin")], "warfarin") is None
    assert ing.select_best_label([], "warfarin") is None


def test_core_sections_present_detects_missing_sections():
    otc = make_label(
        "aspirin", "HUMAN OTC DRUG", indications_and_usage="Uses: pain", warnings="Reye's syndrome"
    )
    present = ing.core_sections_present(otc)
    assert "adverse_reactions" not in present and "warnings" in present


# --------------------------------------------------------------------------- cleaning / documents / chunking


@pytest.mark.parametrize(
    "raw, expected_start",
    [
        ("6 ADVERSE REACTIONS The most common reactions are nausea.", "The most common"),
        ("4 CONTRAINDICATIONS   Severe renal impairment (eGFR < 30).", "Severe renal"),
        ("Warnings Reye's syndrome: Children and teenagers ...", "Reye's syndrome"),
        ("Do not use if you are allergic to ibuprofen or any other pain reliever.", "if you are allergic"),
    ],
)
def test_clean_text_removes_section_header(raw, expected_start):
    assert ing.clean_text(raw).startswith(expected_start)


def test_clean_text_handles_real_otc_label_artifacts():
    """Real aspirin OTC text: repeated opening phrase and square bullets."""
    raw = (
        "Ask a doctor or pharmacist before use if you are Ask a doctor or pharmacist before use "
        "if you are taking a prescription drug for \u25a0 gout \u25a0 diabetes \u25a0 arthritis"
    )
    assert ing.clean_text(raw, strip_header=False) == (
        "Ask a doctor or pharmacist before use if you are taking a prescription drug for\n"
        "- gout\n- diabetes\n- arthritis"
    )
    assert (
        ing.clean_text("Warnings Warnings Reye's syndrome: children should not use this.")
        == "Reye's syndrome: children should not use this."
    )


def test_otc_sections_keep_their_opening_sentence():
    otc = make_label(
        "aspirin",
        "HUMAN OTC DRUG",
        ask_doctor="Ask a doctor before use if \u25a0 you have asthma \u25a0 you have ulcers",
    )
    doc = ing.label_to_documents(otc, "aspirin")[0]
    assert doc.page_content.startswith("Ask a doctor before use if")


def test_clean_text_collapses_whitespace_and_keeps_short_content():
    assert ing.clean_text("Lactic   acidosis\n\n\n  risk") == "Lactic acidosis\nrisk"
    assert ing.clean_text("WARNINGS") == "WARNINGS"  # nothing left after header -> unchanged


def test_label_to_documents_metadata_and_otc_titles():
    otc = make_label(
        "aspirin",
        "HUMAN OTC DRUG",
        set_id="abc",
        warnings="Reye's syndrome warning text.",
        stop_use="Stop use if ringing in the ears.",
    )
    docs = ing.label_to_documents(otc, "aspirin")
    by_field = {d.metadata["section_field"]: d for d in docs}
    assert by_field["stop_use"].metadata["section"] == "Stop Use and Ask a Doctor (OTC label)"
    meta = by_field["warnings"].metadata
    assert meta["drug"] == "aspirin" and meta["label_type"] == "OTC"
    assert meta["source"].endswith("setid=abc")
    assert 'set_id:"abc"' in meta["openfda_url"]


def test_chunk_documents_prefix_size_and_filtering():
    docs = ing.label_to_documents(full_rx_label("metformin"), "metformin")
    chunks = ing.chunk_documents(docs, chunk_size=200, chunk_overlap=40, min_chars=30)
    assert len(chunks) > len(docs)  # sections were split
    for c in chunks:
        assert c.page_content.startswith("Drug: metformin (metformin) | Section: ")
        body = c.page_content.split("\n", 1)[1]
        assert len(body) <= 200
    first_two = [c for c in chunks if c.metadata["section_field"] == "adverse_reactions"][:2]
    assert [c.metadata["chunk_index"] for c in first_two] == [0, 1]


# --------------------------------------------------------------------------- full pipeline


def test_build_knowledge_base_end_to_end(tmp_path, fake_embeddings):
    otc_aspirin = make_label(
        "aspirin",
        "HUMAN OTC DRUG",
        set_id="asp",
        indications_and_usage="Uses temporarily relieves minor aches. " + LONG,
        warnings="Reye's syndrome warning. " + LONG,
    )
    client = FakeClient(
        {"metformin": [full_rx_label("metformin")], "aspirin": [otc_aspirin]}, failing={"warfarin"}
    )
    db_dir = tmp_path / "kb"
    manifest = ing.build_knowledge_base(
        ["metformin", "aspirin", "warfarin", "notadrug"],
        db_dir=db_dir,
        client=client,
        embeddings=fake_embeddings,
        log=lambda m: None,
        request_delay=0,
    )

    drugs = manifest["drugs"]
    assert drugs["metformin"]["status"] == "ok" and drugs["metformin"]["core_sections_missing"] == []
    assert drugs["aspirin"]["label_type"] == "OTC"
    assert "Adverse Reactions (Side Effects)" in drugs["aspirin"]["core_sections_missing"]
    assert drugs["warfarin"]["status"] == "error" and "503" in drugs["warfarin"]["error"]
    assert drugs["notadrug"]["status"] == "not_found"

    # Stored and reloadable from disk, with the manifest next to it.
    saved = json.loads((db_dir / config.MANIFEST_PATH.name).read_text(encoding="utf-8"))
    assert saved["total_chunks"] == manifest["total_chunks"] > 0
    store = open_vector_store(db_dir, fake_embeddings)
    assert collection_count(store) == manifest["total_chunks"]
    assert not (tmp_path / "kb.tmp").exists() and not (tmp_path / "kb.old").exists()


def test_failed_ingestion_keeps_existing_database(tmp_path, fake_embeddings):
    db_dir = tmp_path / "kb"
    ing.build_knowledge_base(
        ["metformin"],
        db_dir=db_dir,
        client=FakeClient({"metformin": [full_rx_label("metformin")]}),
        embeddings=fake_embeddings,
        log=lambda m: None,
        request_delay=0,
    )
    before = collection_count(open_vector_store(db_dir, fake_embeddings))
    release_vector_stores()

    with pytest.raises(IngestionError, match="not changed"):
        ing.build_knowledge_base(
            ["metformin"],
            db_dir=db_dir,
            client=FakeClient({}, failing={"metformin"}),
            embeddings=fake_embeddings,
            log=lambda m: None,
            request_delay=0,
        )
    assert collection_count(open_vector_store(db_dir, fake_embeddings)) == before


def test_rebuild_replaces_existing_database(tmp_path, fake_embeddings):
    db_dir = tmp_path / "kb"
    kwargs = dict(db_dir=db_dir, embeddings=fake_embeddings, log=lambda m: None, request_delay=0)
    ing.build_knowledge_base(
        ["metformin"], client=FakeClient({"metformin": [full_rx_label("metformin")]}), **kwargs
    )
    release_vector_stores()
    m2 = ing.build_knowledge_base(
        ["metformin", "warfarin"],
        client=FakeClient(
            {"metformin": [full_rx_label("metformin")], "warfarin": [full_rx_label("warfarin")]}
        ),
        **kwargs,
    )
    assert collection_count(open_vector_store(db_dir, fake_embeddings)) == m2["total_chunks"]
    assert ing.load_manifest(db_dir)["drugs"]["warfarin"]["status"] == "ok"


def test_swap_retries_transient_windows_lock(tmp_path, monkeypatch):
    """A briefly locked folder (antivirus etc.) must not abort the swap."""
    tmp_dir, db_dir = tmp_path / "kb.tmp", tmp_path / "kb"
    tmp_dir.mkdir()
    (tmp_dir / "new.txt").write_text("new")
    db_dir.mkdir()
    (db_dir / "old.txt").write_text("old")

    real_rename, failures = type(tmp_dir).rename, {"left": 2}

    def flaky_rename(self, target):
        if self == tmp_dir and failures["left"]:
            failures["left"] -= 1
            raise PermissionError(5, "Access is denied")
        return real_rename(self, target)

    monkeypatch.setattr(type(tmp_dir), "rename", flaky_rename)
    monkeypatch.setattr(ing.time, "sleep", lambda s: None)
    ing._swap_in_new_db(tmp_dir, db_dir)
    assert (db_dir / "new.txt").exists() and not tmp_dir.exists()
    assert not (tmp_path / "kb.old").exists()


def test_swap_rolls_back_when_lock_persists(tmp_path, monkeypatch):
    tmp_dir, db_dir = tmp_path / "kb.tmp", tmp_path / "kb"
    tmp_dir.mkdir()
    db_dir.mkdir()
    (db_dir / "old.txt").write_text("old")
    real_rename = type(tmp_dir).rename

    def locked(self, target):
        if self == tmp_dir:
            raise PermissionError(5, "Access is denied")
        return real_rename(self, target)

    monkeypatch.setattr(type(tmp_dir), "rename", locked)
    monkeypatch.setattr(ing.time, "sleep", lambda s: None)
    with pytest.raises(IngestionError, match="previous database was kept"):
        ing._swap_in_new_db(tmp_dir, db_dir)
    assert (db_dir / "old.txt").exists()


def test_load_manifest_missing_returns_none(tmp_path):
    assert ing.load_manifest(tmp_path / "nothing") is None


# --------------------------------------------------------------------------- live API


@pytest.mark.network
def test_live_openfda_metformin_label_has_core_sections():
    client = ing.OpenFDAClient()
    label = ing.select_best_label(client.fetch_candidates("metformin"), "metformin")
    assert label is not None and ing.is_prescription(label)
    assert {"adverse_reactions", "contraindications"} <= set(ing.core_sections_present(label))
