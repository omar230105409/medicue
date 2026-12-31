"""scripts/demo_data.py: the invented patient for demos."""

import re
from collections import Counter
from datetime import UTC, datetime, timedelta

import pytest
import time_machine
from sqlalchemy import delete, func, select

from app.config import settings
from app.core.security import hash_token
from app.database import SessionLocal
from app.models import Caregiver, Device, DoseLog, Medicine, MedicineCatalog, Notification, Schedule, User
from scripts import demo_data
from scripts.demo_data import CAREGIVER_EMAIL, PATIENT_EMAIL, SERIAL, create_demo, demo_exists, remove_demo
from tests.conftest import PASSWORD, make_user
from tests.factories import make_device, make_medicine, make_snapshot, use_temp_storage

API = "/api/v1"


@pytest.fixture
def demo(frozen_now, db):
    """The demo made on Thursday 26 November 2026 at 12:00 in Cairo."""
    return create_demo(db, PASSWORD, PASSWORD)


def login(client, email: str) -> dict[str, str]:
    response = client.post(f"{API}/auth/login", json={"email": email, "password": PASSWORD})
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def rows(db) -> dict[str, int]:
    tables = (User, Device, Medicine, Schedule, DoseLog, Caregiver, Notification)
    return {table.__tablename__: db.scalar(select(func.count()).select_from(table)) for table in tables}


# ---------------------------------------------------------------- what the app shows


def test_two_weeks_with_a_bit_of_everything(demo, frozen_now, db):
    # Decided: 13 full days of 5 doses, and today's 08:00 and 09:00 (67). To come: 3 today, 5 tomorrow.
    assert demo.doses == {"taken": 59, "late": 4, "missed": 3, "skipped": 1, "pending": 8}
    doses = list(db.scalars(select(DoseLog)))
    assert {dose.verified_by for dose in doses if dose.status == "taken"} == {"camera", "device", "app"}
    assert all((dose.confidence is not None) == (dose.verified_by == "camera") for dose in doses)
    assert all(dose.scheduled_at > frozen_now for dose in doses if dose.status == "pending")
    assert all(dose.taken_at <= frozen_now for dose in doses if dose.taken_at)
    assert sum(dose.needs_confirmation for dose in doses) == 1


def test_the_patients_screens(demo, client):
    headers = login(client, PATIENT_EMAIL)

    today = client.get(f"{API}/doses/today", headers=headers).json()
    assert Counter(dose["status"] for dose in today) == {"taken": 2, "pending": 3}

    (device,) = client.get(f"{API}/devices", headers=headers).json()
    assert device["serial_number"] == SERIAL and device["is_online"] is True
    slots = client.get(f"{API}/devices/{device['id']}/slots", headers=headers).json()
    assert [(slot["medicine_name"], slot["pills_remaining"]) for slot in slots] == [
        ("Glucophage 500 mg", 18),
        ("Concor 5 mg", 16),
        ("Aspocid 75 mg", 11),
        ("Lipitor 20 mg", 4),
    ]

    alerts = client.get(f"{API}/notifications", headers=headers).json()
    assert Counter(alert["type"] for alert in alerts) == {
        "dose_missed": 3,
        "dose_unconfirmed": 1,
        "low_supply": 1,
        "caregiver_accepted": 1,
    }
    assert {alert["type"] for alert in alerts if alert["read_at"] is None} == {
        "low_supply",
        "dose_unconfirmed",
    }
    missed = [alert for alert in alerts if alert["type"] == "dose_missed"]
    assert len({alert["created_at"][:10] for alert in missed}) == 3  # each on its own day, not all today

    report = client.get(f"{API}/reports/weekly", headers=headers).json()
    assert 80 <= report["adherence_percent"] < 100
    assert len(report["by_medicine"]) == 4


def test_the_caregivers_screens(demo, client):
    headers = login(client, CAREGIVER_EMAIL)
    (link,) = client.get(f"{API}/caregivers/patients", headers=headers).json()
    assert link["patient"]["email"] == PATIENT_EMAIL and link["status"] == "accepted"
    doses = client.get(f"{API}/caregivers/patients/{link['patient']['id']}/doses/today", headers=headers)
    assert len(doses.json()) == 5
    alerts = client.get(f"{API}/notifications", headers=headers).json()
    assert Counter(alert["type"] for alert in alerts) == {"caregiver_missed": 3, "caregiver_invite": 1}


def test_a_dose_that_is_due_now_stays_open(db):
    dose_time = datetime(2026, 11, 26, 12, 0, tzinfo=UTC)  # 14:00 in Cairo
    with time_machine.travel(dose_time + timedelta(minutes=10), tick=False):
        create_demo(db, PASSWORD, PASSWORD)
    assert db.scalar(select(DoseLog.status).where(DoseLog.scheduled_at == dose_time)) == "pending"


@pytest.mark.parametrize("hour", [0, 7, 19, 22])  # UTC; 0 is 02:00 and 22 is midnight in Cairo
def test_it_works_at_any_time_of_day(db, hour):
    with time_machine.travel(datetime(2027, 1, 14, hour, 5, tzinfo=UTC), tick=False):
        demo = create_demo(db, PASSWORD, PASSWORD)
        assert (demo.doses["missed"], demo.doses["late"], demo.doses["skipped"]) == (3, 4, 1)
        assert not db.scalar(select(func.count()).where(DoseLog.taken_at > datetime.now(UTC)))


def test_the_bottle_has_the_printed_drawer(demo, db):
    device = db.scalar(select(Device).where(Device.serial_number == SERIAL))
    assert device.hardware_version == settings.default_hardware_version == "drawer-v2"


# ---------------------------------------------------------------- removing


def test_remove_deletes_only_the_demo(frozen_now, db):
    other = make_user(db, email="real@example.com")
    make_medicine(db, other)
    make_device(db, owner=other, serial="MC-REAL-1")
    borrowed = make_device(db, serial="MC-REAL-2")
    before = rows(db)

    create_demo(db, PASSWORD, PASSWORD)
    patient = db.scalar(select(User).where(User.email == PATIENT_EMAIL))
    borrowed.owner_id = patient.id  # the team's real bottle, paired with the demo patient
    db.commit()
    catalogue = db.scalar(select(func.count()).select_from(MedicineCatalog))

    assert remove_demo(db) == 3
    db.expire_all()

    assert rows(db) == before
    assert not demo_exists(db)
    assert db.get(Device, borrowed.id).owner_id is None
    assert db.scalar(select(func.count()).select_from(MedicineCatalog)) == catalogue
    assert remove_demo(db) == 0


# ---------------------------------------------------------------- the command, really committing


@pytest.fixture
def clean_database():
    """Nothing of the demo before or after, the catalogue included."""

    def clean():
        with SessionLocal() as db:
            remove_demo(db)
            db.execute(delete(MedicineCatalog))
            db.commit()

    clean()
    yield
    clean()


def saved() -> dict[str, int]:
    with SessionLocal() as db:
        return rows(db)


def test_nothing_happens_without_yes(clean_database, capsys, monkeypatch):
    monkeypatch.setattr(settings, "database_url", "postgresql+psycopg://user:hunter2@db.example.org:5432/x")
    before = saved()
    assert demo_data.main([]) == 2
    assert demo_data.main(["--remove"]) == 2
    out = capsys.readouterr().out
    assert "Database host: db.example.org" in out
    assert "hunter2" not in out and "user" not in out
    assert saved() == before


def test_create_twice_then_remove(clean_database, capsys):
    empty = saved()
    assert demo_data.main(["--yes"]) == 0
    out = capsys.readouterr().out
    passwords = re.findall(r"@example\.com\s+(\S+)", out)
    assert len(set(passwords)) == 2 and all(len(password) >= 12 for password in passwords)
    created = saved()
    with SessionLocal() as db:
        device = db.scalar(select(Device).where(Device.serial_number == SERIAL))
        assert device.device_secret_hash == hash_token(re.search(r"secret (\S+)", out).group(1))

    assert demo_data.main(["--yes"]) == 0
    out = capsys.readouterr().out
    assert "already there" in out and not re.findall(r"@example\.com\s+\S+", out)
    assert saved() == created

    assert demo_data.main(["--yes", "--remove"]) == 0
    assert "removed" in capsys.readouterr().out
    assert saved() == empty
    assert demo_data.main(["--yes", "--remove"]) == 0
    assert "no demo data" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("backend", "host", "status", "code"),
    [
        ("local", "db.example.org", "done", 1),  # the server's photos can't be reached from here
        ("local", "db.example.org", "deleted", 0),  # no photo left
        ("local", "localhost", "done", 0),  # the photos are on this machine
        ("supabase", "db.example.org", "done", 0),
    ],
)
def test_remove_never_leaves_photos_behind(
    clean_database, capsys, monkeypatch, tmp_path, backend, host, status, code
):
    assert demo_data.main(["--yes"]) == 0
    storage = use_temp_storage(monkeypatch, tmp_path)
    with SessionLocal() as db:
        device = db.scalar(select(Device).where(Device.serial_number == SERIAL))
        make_snapshot(db, device, datetime.now(UTC), "capture-0001", storage, status=status)
        db.commit()
    before = saved()
    # Only the setting changes; the connection stays the test database.
    monkeypatch.setattr(settings, "database_url", f"postgresql+psycopg://u:p@{host}:5432/x")
    monkeypatch.setattr(settings, "storage_backend", backend)

    assert demo_data.main(["--yes", "--remove"]) == code
    captured = capsys.readouterr()
    if code:
        assert saved() == before
        assert "Nothing was removed" in captured.err and "removed." not in captured.out
        monkeypatch.setattr(settings, "storage_backend", "supabase")  # so the clean-up may delete it
    else:
        assert "removed." in captured.out and saved()["users"] == before["users"] - 2


def test_a_failure_halfway_leaves_nothing(clean_database, monkeypatch):
    empty = saved()

    def broken(*args):
        raise RuntimeError("stopped halfway")

    monkeypatch.setattr(demo_data, "_play", broken)
    with pytest.raises(RuntimeError, match="halfway"):
        demo_data.main(["--yes"])
    assert saved() == empty


def test_your_own_password(clean_database, capsys):
    assert demo_data.main(["--yes", "--password", "short"]) == 1
    captured = capsys.readouterr()
    assert "at least 8 characters" in captured.err and "short" not in captured.err.replace("shorter", "")
    assert demo_data.main(["--yes", "--password", "my-own-password"]) == 0
    assert capsys.readouterr().out.count("my-own-password") == 2
