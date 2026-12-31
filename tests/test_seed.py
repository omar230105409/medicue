import json
import re

import pytest
from sqlalchemy import func, select

from app.core.security import hash_token
from app.exceptions import Conflict, NotFound
from app.models import Device, MedicineCatalog
from scripts import seed
from scripts.seed import (
    CATALOG_FILE,
    load_catalog,
    reset_pairing,
    reset_secret,
    seed_catalog,
    seed_devices,
)
from tests.factories import make_device


def catalog_count(db) -> int:
    return db.scalar(select(func.count()).select_from(MedicineCatalog))


def device(db, serial: str) -> Device:
    return db.scalar(select(Device).where(Device.serial_number == serial))


# --- catalog data file ----------------------------------------------------------------------


def test_catalog_file_is_marked_as_sample_data():
    data = json.loads(CATALOG_FILE.read_text(encoding="utf-8"))
    assert "not medical advice" in data["_comment"].lower()
    assert len(data["items"]) >= 30


def test_catalog_items_are_complete_and_unique():
    items = load_catalog()
    keys = [(item["name"].lower(), item.get("strength") or "") for item in items]
    assert len(keys) == len(set(keys))
    for item in items:
        assert set(item) == set(seed.CATALOG_FIELDS)
        assert all(isinstance(value, str) and value.strip() for value in item.values())


# --- seed_catalog ---------------------------------------------------------------------------


def test_seed_catalog_is_idempotent(db):
    items = load_catalog()
    assert seed_catalog(db, items) == len(items)
    assert seed_catalog(db, items) == 0
    assert catalog_count(db) == len(items)


def test_seed_catalog_matches_on_lowercase_name_and_strength(db):
    db.add(MedicineCatalog(name="Panadol", strength="500 mg"))
    db.add(MedicineCatalog(name="Rennie", strength=None))
    db.commit()
    added = seed_catalog(
        db,
        [
            {"name": " PANADOL ", "strength": "500 mg"},  # exists
            {"name": "panadol", "strength": "1000 mg"},  # new strength
            {"name": "Rennie", "strength": ""},  # no strength == empty strength
            {"name": "Rennie"},
            {"name": "Brufen", "strength": "400 mg", "generic_name": "Ibuprofen", "ignored": "x"},
            {"name": "brufen", "strength": "400 mg"},  # duplicate within the same batch
        ],
    )
    assert added == 2
    brufen = db.scalar(select(MedicineCatalog).where(MedicineCatalog.name == "Brufen"))
    assert brufen.generic_name == "Ibuprofen"
    assert brufen.form is None


# --- seed_devices ---------------------------------------------------------------------------


def test_seed_devices_creates_bottles_with_slots_and_hashed_secrets(db):
    created = seed_devices(db, 2, 3)

    assert [serial for serial, _, _ in created] == ["MC-0001", "MC-0002"]
    for serial, secret, code in created:
        bottle = device(db, serial)
        assert sorted(slot.slot_number for slot in bottle.slots) == [1, 2, 3]
        assert all(slot.medicine_id is None and slot.pills_remaining == 0 for slot in bottle.slots)
        assert bottle.owner_id is None
        assert re.fullmatch(r"\d{6}", code)
        assert len(secret) >= 40
        assert bottle.device_secret_hash == hash_token(secret) != secret
        assert bottle.pairing_code_hash == hash_token(code) != code
    assert created[0][1] != created[1][1]


def test_seed_devices_again_only_adds_missing_bottles(db):
    first = {serial: secret for serial, secret, _ in seed_devices(db, 2, 4)}
    hashes = {serial: device(db, serial).device_secret_hash for serial in first}

    second = seed_devices(db, 3, 4)

    assert [serial for serial, _, _ in second] == ["MC-0003"]
    assert {serial: device(db, serial).device_secret_hash for serial in first} == hashes
    assert db.scalar(select(func.count()).select_from(Device)) == 3
    assert seed_devices(db, 3, 4) == []


def test_seed_devices_leaves_existing_bottle_alone(db, user):
    existing = make_device(db, owner=user, serial="MC-0001", slots=2)
    secret_hash = existing.device_secret_hash

    created = seed_devices(db, 1, 4)

    assert created == []
    db.refresh(existing)
    assert existing.owner_id == user.id
    assert existing.device_secret_hash == secret_hash
    assert len(existing.slots) == 2


def test_seed_zero_devices(db):
    assert seed_devices(db, 0, 4) == []


# --- reset_pairing / reset_secret -----------------------------------------------------------


def test_reset_pairing_on_unpaired_bottle(db):
    bottle = make_device(db, serial="MC-0001")
    old_hash = bottle.pairing_code_hash

    code = reset_pairing(db, "MC-0001")

    assert re.fullmatch(r"\d{6}", code)
    assert bottle.pairing_code_hash == hash_token(code)
    assert bottle.pairing_code_hash != old_hash or code == "482913"


def test_reset_pairing_after_unpair_sets_a_code_again(db):
    bottle = make_device(db, serial="MC-0001", pairing_code=None)
    code = reset_pairing(db, "MC-0001")
    assert bottle.pairing_code_hash == hash_token(code)


def test_reset_pairing_refuses_owned_bottle(db, user):
    bottle = make_device(db, owner=user, serial="MC-0001", pairing_code=None)
    with pytest.raises(Conflict) as exc_info:
        reset_pairing(db, "MC-0001")
    assert exc_info.value.code == "DEVICE_ALREADY_PAIRED"
    assert bottle.pairing_code_hash is None


def test_reset_secret_changes_hash(db, user):
    bottle = make_device(db, owner=user, serial="MC-0001")
    old_hash = bottle.device_secret_hash

    secret = reset_secret(db, "MC-0001")

    assert bottle.device_secret_hash == hash_token(secret) != old_hash
    assert bottle.owner_id == user.id


@pytest.mark.parametrize("reset", [reset_pairing, reset_secret])
def test_reset_unknown_bottle(db, reset):
    with pytest.raises(NotFound) as exc_info:
        reset(db, "MC-9999")
    assert exc_info.value.code == "DEVICE_NOT_FOUND"


# --- main() ---------------------------------------------------------------------------------


class KeepOpen:
    """The test session, with close() disabled so main() can't end the test transaction."""

    def __init__(self, session):
        self._session = session

    def __getattr__(self, name):
        return getattr(self._session, name)

    def close(self):
        pass


@pytest.fixture
def run(db, monkeypatch, capsys):
    monkeypatch.setattr(seed, "SessionLocal", lambda: KeepOpen(db))

    def runner(*argv: str) -> tuple[int, str, str]:
        code = seed.main(list(argv))
        out, err = capsys.readouterr()
        return code, out, err

    return runner


def table_rows(output: str) -> dict[str, tuple[str, str]]:
    rows = {}
    for line in output.splitlines():
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        if cells[0].startswith("MC-"):
            rows[cells[0]] = (cells[1], cells[2])
    return rows


def test_main_seeds_catalog_and_bottles_and_prints_plain_values_once(db, run):
    total = len(load_catalog())

    code, out, _ = run("--devices", "2", "--slots", "2")

    assert code == 0
    assert f"Catalog: added {total}, already present 0." in out
    assert "Bottles: created 2, already present 0." in out
    rows = table_rows(out)
    assert set(rows) == {"MC-0001", "MC-0002"}
    for serial, (pairing_code, secret) in rows.items():
        bottle = device(db, serial)
        assert bottle.pairing_code_hash == hash_token(pairing_code)
        assert bottle.device_secret_hash == hash_token(secret)
        assert len(bottle.slots) == 2

    code, out, _ = run("--devices", "2")

    assert code == 0
    assert f"Catalog: added 0, already present {total}." in out
    assert "Bottles: created 0, already present 2." in out
    assert table_rows(out) == {}


def test_main_defaults_to_three_bottles_with_four_slots(db, run):
    code, out, _ = run()
    assert code == 0
    assert set(table_rows(out)) == {"MC-0001", "MC-0002", "MC-0003"}
    assert all(len(device(db, serial).slots) == 4 for serial in table_rows(out))


@pytest.mark.parametrize("argv", [["--catalog-only"], ["--devices", "0"]])
def test_main_catalog_only(db, run, argv):
    code, out, _ = run(*argv)
    assert code == 0
    assert "Catalog: added" in out
    assert "Bottles" not in out
    assert db.scalar(select(func.count()).select_from(Device)) == 0


def test_main_custom_catalog_file(db, run, tmp_path):
    path = tmp_path / "catalog.json"
    path.write_text(json.dumps({"items": [{"name": "Testol", "strength": "1 mg"}]}), encoding="utf-8")
    code, out, _ = run("--catalog-only", "--catalog-file", str(path))
    assert code == 0
    assert "Catalog: added 1, already present 0." in out
    assert catalog_count(db) == 1


def test_main_resets_pairing_and_secret(db, run):
    seed_devices(db, 2, 4)

    code, out, _ = run("--catalog-only", "--reset-pairing", "MC-0001", "--reset-secret", "MC-0002")

    assert code == 0
    rows = table_rows(out)
    pairing_code, unchanged = rows["MC-0001"]
    assert unchanged == "(unchanged)"
    assert device(db, "MC-0001").pairing_code_hash == hash_token(pairing_code)
    unchanged, secret = rows["MC-0002"]
    assert unchanged == "(unchanged)"
    assert device(db, "MC-0002").device_secret_hash == hash_token(secret)


def test_main_reports_reset_errors(db, run, user):
    make_device(db, owner=user, serial="MC-0001")

    code, out, err = run(
        "--catalog-only",
        "--reset-pairing",
        "MC-0001",
        "--reset-secret",
        "MC-9999",
        "--reset-secret",
        "MC-0001",
    )

    assert code == 1
    assert "MC-0001 is paired with an account" in err
    assert "No bottle with serial MC-9999." in err
    assert set(table_rows(out)) == {"MC-0001"}  # the secret reset that worked is still shown


@pytest.mark.parametrize("argv", [["--devices", "-1"], ["--slots", "0"], ["--devices", "x"]])
def test_main_rejects_bad_arguments(run, argv):
    with pytest.raises(SystemExit) as exc_info:
        run(*argv)
    assert exc_info.value.code == 2


def test_main_gives_a_bottle_the_printed_drawer(db, run):
    run("--devices", "1")
    device = db.scalar(select(Device).where(Device.serial_number == "MC-0001"))
    assert device.hardware_version == "drawer-v2"  # new bottles have it already
    device.hardware_version, device.slot_positions = "drawer-v1", {"edges": []}
    db.commit()

    code, out, err = run("--catalog-only", "--printed-drawer", "MC-0001", "--printed-drawer", "MC-9999")
    assert code == 1 and "MC-0001: drawer layout drawer-v2." in out and "MC-9999" in err
    db.refresh(device)
    assert (device.hardware_version, device.slot_positions) == ("drawer-v2", None)
