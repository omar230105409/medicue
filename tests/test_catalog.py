import pytest

from app.exceptions import NotFound
from app.main import app
from app.models import MedicineCatalog
from app.routers import catalog as catalog_router
from app.services.catalog_service import get_catalog_item, search_catalog
from scripts.seed import load_catalog, seed_catalog
from tests.factories import make_catalog_item

CATALOG = "/api/v1/catalog"
ITEM_FIELDS = {"id", "name", "generic_name", "strength", "form", "uses", "warnings"}


@pytest.fixture(scope="module", autouse=True)
def catalog_routes():
    """Mount the catalog router if main.py doesn't yet (a no-op once it does)."""
    if not any(getattr(route, "path", None) == CATALOG for route in app.routes):
        app.include_router(catalog_router.router, prefix="/api/v1")


@pytest.fixture
def seeded(db) -> int:
    return seed_catalog(db, load_catalog())


def names(items: list[MedicineCatalog]) -> list[str]:
    return [item.name for item in items]


# --- search: what it finds ----------------------------------------------------------------


def test_finds_by_brand_name(db, seeded):
    assert names(search_catalog(db, "Concor"))[0] == "Concor"


def test_finds_by_generic_name(db, seeded):
    results = search_catalog(db, "bisoprolol")
    assert results[0].name == "Concor"
    assert results[0].generic_name == "Bisoprolol"


@pytest.mark.parametrize(
    ("typo", "expected"),
    [("paracetmol", {"Panadol", "Abimol"}), ("glucofag", {"Glucophage"}), ("warfrin", {"Marevan"})],
)
def test_tolerates_typos(db, seeded, typo, expected):
    results = search_catalog(db, typo)
    assert set(names(results)[: len(expected)]) == expected


def test_finds_partial_input(db, seeded):
    assert set(names(search_catalog(db, "parac"))[:2]) == {"Panadol", "Abimol"}
    metf = names(search_catalog(db, "metf"))
    assert metf[:2] == ["Glucophage", "Glucophage"]
    assert "Galvus Met" in metf


def test_is_case_insensitive(db, seeded):
    lower = [item.id for item in search_catalog(db, "panadol")]
    assert [item.id for item in search_catalog(db, "pAnAdOL")] == lower
    assert names(search_catalog(db, "PANADOL"))[0] == "Panadol"


def test_trims_and_collapses_whitespace(db, seeded):
    assert names(search_catalog(db, "   galvus    met  "))[0] == "Galvus Met"


def test_same_brand_different_strengths_are_ordered_by_insertion(db, seeded):
    results = search_catalog(db, "glucophage")
    assert [item.strength for item in results[:2]] == ["500 mg", "1000 mg"]


def test_unrelated_query_finds_nothing(db, seeded):
    assert search_catalog(db, "xyzzy") == []


# --- search: ranking ----------------------------------------------------------------------


def test_ranks_exact_then_brand_prefix_then_generic_prefix_then_substring_then_fuzzy(db):
    fuzzy = make_catalog_item(db, "Concur")
    substring = make_catalog_item(db, "Biconcor")
    generic_prefix = make_catalog_item(db, "Zeta", generic_name="Concorian")
    brand_prefix = make_catalog_item(db, "Concor Plus")
    exact = make_catalog_item(db, "Concor")
    make_catalog_item(db, "Unrelated", generic_name="Nothing alike")

    ids = [item.id for item in search_catalog(db, "concor")]

    assert ids == [exact.id, brand_prefix.id, generic_prefix.id, substring.id, fuzzy.id]


def test_exact_generic_name_beats_brand_prefix(db):
    prefix = make_catalog_item(db, "Ibuprofen Plus", generic_name="Ibuprofen + Caffeine")
    exact_generic = make_catalog_item(db, "Brufen", generic_name="Ibuprofen")
    assert [item.id for item in search_catalog(db, "ibuprofen")] == [exact_generic.id, prefix.id]


def test_ties_are_broken_by_name(db):
    make_catalog_item(db, "Zolid", generic_name="Samedrug")
    make_catalog_item(db, "Alpha", generic_name="Samedrug")
    assert names(search_catalog(db, "samedrug")) == ["Alpha", "Zolid"]


# --- search: input limits -------------------------------------------------------------------


@pytest.mark.parametrize("q", ["", " ", "a", "  a  "])
def test_short_query_returns_nothing(db, seeded, q):
    assert search_catalog(db, q) == []


def test_two_letter_query_matches_substrings_only(db, seeded):
    results = search_catalog(db, "ab")
    assert results
    assert names(results)[0] == "Abimol"  # brand prefix first
    for item in results:
        assert "ab" in item.name.lower() or "ab" in (item.generic_name or "").lower()


@pytest.mark.parametrize("q", ["%%", "__", "%_%", "\\\\"])
def test_like_wildcards_are_literal(db, seeded, q):
    assert search_catalog(db, q) == []


def test_wildcard_characters_can_still_match_literally(db):
    item = make_catalog_item(db, "Odd_Name 100%")
    assert [found.id for found in search_catalog(db, "_name 100%")] == [item.id]


def test_limit_is_applied_and_clamped(db):
    db.add_all([MedicineCatalog(name=f"Drug {n:02d}") for n in range(1, 56)])
    db.commit()
    assert len(search_catalog(db, "drug")) == 20
    assert names(search_catalog(db, "drug", limit=3)) == ["Drug 01", "Drug 02", "Drug 03"]
    assert len(search_catalog(db, "drug", limit=0)) == 1
    assert len(search_catalog(db, "drug", limit=500)) == 50


# --- get one item ---------------------------------------------------------------------------


def test_get_catalog_item(db):
    item = make_catalog_item(db, "Panadol", generic_name="Paracetamol", strength="500 mg")
    assert get_catalog_item(db, item.id) is item


def test_get_unknown_catalog_item(db):
    with pytest.raises(NotFound) as exc_info:
        get_catalog_item(db, 987654)
    assert exc_info.value.code == "CATALOG_ITEM_NOT_FOUND"


# --- HTTP -----------------------------------------------------------------------------------


def test_search_requires_login(client):
    response = client.get(CATALOG, params={"q": "panadol"})
    assert response.status_code == 401
    assert response.json()["code"] == "NOT_AUTHENTICATED"


def test_get_item_requires_login(client, db):
    item = make_catalog_item(db, "Panadol")
    assert client.get(f"{CATALOG}/{item.id}").status_code == 401


@pytest.mark.parametrize(
    "params",
    [{}, {"q": "a"}, {"q": "x" * 101}, {"q": "panadol", "limit": 0}, {"q": "panadol", "limit": 51}],
)
def test_search_validates_query_params(client, auth_headers, params):
    response = client.get(CATALOG, params=params, headers=auth_headers)
    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"


def test_search_returns_items(client, auth_headers, seeded):
    response = client.get(CATALOG, params={"q": "glucofag", "limit": 1}, headers=auth_headers)
    assert response.status_code == 200
    body = response.json()
    assert len(body) == 1
    assert set(body[0]) == ITEM_FIELDS
    assert body[0]["name"] == "Glucophage"
    assert body[0]["generic_name"] == "Metformin"


def test_search_with_only_spaces_returns_empty_list(client, auth_headers, seeded):
    response = client.get(CATALOG, params={"q": "   "}, headers=auth_headers)
    assert response.status_code == 200
    assert response.json() == []


def test_get_item(client, auth_headers, db):
    item = make_catalog_item(db, "Panadol", generic_name="Paracetamol", strength="500 mg", form="tablet")
    response = client.get(f"{CATALOG}/{item.id}", headers=auth_headers)
    assert response.status_code == 200
    assert response.json() == {
        "id": item.id,
        "name": "Panadol",
        "generic_name": "Paracetamol",
        "strength": "500 mg",
        "form": "tablet",
        "uses": None,
        "warnings": None,
    }


def test_get_item_not_found(client, auth_headers):
    response = client.get(f"{CATALOG}/987654", headers=auth_headers)
    assert response.status_code == 404
    assert response.json()["code"] == "CATALOG_ITEM_NOT_FOUND"


def test_get_item_rejects_non_integer_id(client, auth_headers):
    assert client.get(f"{CATALOG}/abc", headers=auth_headers).status_code == 422
