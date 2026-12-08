"""Offline sync (GET /sync), snooze from the app and safe retries (migration 0010, plan T2-5).

Sync tests use the database's real clock (updated_at comes from it), so they don't freeze time.
"""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, text

from app import jobs
from app.models import DoseLog, Medicine, Slot, SyncDeletion
from app.services import sync_service
from tests.conftest import make_user
from tests.factories import DEVICE_SECRET, make_dose_log, make_slot_schedule

SYNC = "/api/v1/sync"
DOSES = "/api/v1/doses"


def mins(n: float) -> timedelta:
    return timedelta(minutes=n)


def backdate(db, table: str, hours: int = 2) -> None:
    """Make every row of `table` look unchanged for `hours` (the trigger would stamp a normal UPDATE)."""
    db.execute(text(f"ALTER TABLE {table} DISABLE TRIGGER {table}_set_updated_at"))
    db.execute(text(f"UPDATE {table} SET updated_at = clock_timestamp() - make_interval(hours => {hours})"))
    db.execute(text(f"ALTER TABLE {table} ENABLE TRIGGER {table}_set_updated_at"))
    db.commit()


def backdate_all(db) -> None:
    for table in ("medicines", "schedules", "dose_logs"):
        backdate(db, table)


def sync(client, headers, since: datetime, status: int = 200) -> dict:
    response = client.get(SYNC, params={"since": since.isoformat()}, headers=headers)
    assert response.status_code == status, response.text
    return response.json()


@pytest.fixture
def db_now(db) -> datetime:
    return sync_service.database_now(db)


@pytest.fixture
def schedule(db, user):
    return make_slot_schedule(db, user)


# ---------------------------------------------------------------- sync


def test_sync_returns_only_what_changed(db, client, user, auth_headers, schedule, db_now):
    due = make_dose_log(db, schedule, db_now - mins(5))
    later = make_dose_log(db, schedule, db_now + timedelta(hours=6))
    backdate_all(db)
    since = sync_service.database_now(db) - mins(30)

    assert sync(client, auth_headers, since) | {"server_time": None, "next_since": None} == {
        "server_time": None,
        "next_since": None,
        "medicines": [],
        "schedules": [],
        "doses": [],
        "deleted_dose_ids": [],
    }

    assert client.post(f"{DOSES}/{due.id}/take", headers=auth_headers).status_code == 200
    renamed = client.patch(
        f"/api/v1/medicines/{schedule.medicine_id}", json={"name": "Panadol Extra"}, headers=auth_headers
    )
    assert renamed.status_code == 200, renamed.text

    body = sync(client, auth_headers, since)
    assert [m["name"] for m in body["medicines"]] == ["Panadol Extra"]
    assert body["schedules"] == []
    assert [(d["id"], d["status"]) for d in body["doses"]] == [(str(due.id), "taken")]
    assert str(later.id) not in {d["id"] for d in body["doses"]}
    assert body["deleted_dose_ids"] == []


def test_next_since_steps_back_a_little(client, auth_headers, db_now):
    body = sync(client, auth_headers, db_now - mins(1))
    server_time = datetime.fromisoformat(body["server_time"])
    assert datetime.fromisoformat(body["next_since"]) == server_time - sync_service.SYNC_OVERLAP


def test_stopping_a_schedule_sends_it_and_its_deleted_doses(db, client, auth_headers, schedule, db_now):
    past = make_dose_log(db, schedule, db_now - timedelta(hours=3), status="taken")
    future = [make_dose_log(db, schedule, db_now + timedelta(days=n)) for n in (1, 2)]
    backdate_all(db)
    since = sync_service.database_now(db) - mins(30)

    assert client.delete(f"/api/v1/schedules/{schedule.id}", headers=auth_headers).status_code == 204

    body = sync(client, auth_headers, since)
    assert [(s["id"], s["is_active"]) for s in body["schedules"]] == [(str(schedule.id), False)]
    assert sorted(body["deleted_dose_ids"]) == sorted(str(dose.id) for dose in future)
    assert str(past.id) not in body["deleted_dose_ids"]
    assert db.get(DoseLog, past.id) is not None


def test_editing_a_schedule_replaces_its_future_doses(db, client, auth_headers, schedule, db_now):
    tomorrow = make_dose_log(db, schedule, db_now + timedelta(days=1))
    backdate_all(db)
    since = sync_service.database_now(db) - mins(30)

    response = client.patch(
        f"/api/v1/schedules/{schedule.id}", json={"times": ["21:00"]}, headers=auth_headers
    )
    assert response.status_code == 200, response.text

    body = sync(client, auth_headers, since)
    assert str(tomorrow.id) in body["deleted_dose_ids"]
    new_ids = {d["id"] for d in body["doses"]}
    assert new_ids and str(tomorrow.id) not in new_ids
    assert {d["scheduled_at"][11:16] for d in body["doses"]} == {"21:00"}  # the test user is on UTC


def test_archived_medicine_is_sent_so_the_app_can_hide_it(db, client, auth_headers, schedule, db_now):
    backdate_all(db)
    since = sync_service.database_now(db) - mins(30)

    assert client.delete(f"/api/v1/medicines/{schedule.medicine_id}", headers=auth_headers).status_code == 204

    body = sync(client, auth_headers, since)
    assert [(m["id"], m["is_active"]) for m in body["medicines"]] == [(str(schedule.medicine_id), False)]
    assert [(s["id"], s["is_active"]) for s in body["schedules"]] == [(str(schedule.id), False)]


def test_other_peoples_changes_are_not_sent(db, client, auth_headers, db_now):
    other = make_user(db, email="other@example.com")
    other_schedule = make_slot_schedule(db, other, serial="MC-OTHER-01")
    doomed = make_dose_log(db, other_schedule, db_now + timedelta(days=1))
    db.execute(text("DELETE FROM dose_logs WHERE id = :id"), {"id": doomed.id})
    db.commit()

    body = sync(client, auth_headers, db_now - timedelta(hours=1))
    assert body["medicines"] == body["schedules"] == body["doses"] == body["deleted_dose_ids"] == []


def test_an_update_that_changes_nothing_keeps_updated_at(db, schedule):
    backdate(db, "medicines")
    medicine = db.get(Medicine, schedule.medicine_id)
    db.refresh(medicine)
    before = medicine.updated_at

    db.execute(text("UPDATE medicines SET name = name WHERE id = :id"), {"id": medicine.id})
    db.commit()
    db.refresh(medicine)
    assert medicine.updated_at == before

    db.execute(text("UPDATE medicines SET notes = 'after food' WHERE id = :id"), {"id": medicine.id})
    db.commit()
    db.refresh(medicine)
    assert medicine.updated_at > before


@pytest.mark.parametrize(
    ("offset", "code"),
    [(-sync_service.SYNC_MAX_AGE - mins(1), "SYNC_TOO_OLD"), (timedelta(hours=1), "SYNC_SINCE_IN_FUTURE")],
)
def test_since_must_be_recent(client, auth_headers, db_now, offset, code):
    assert sync(client, auth_headers, db_now + offset, status=400)["code"] == code


@pytest.mark.parametrize("params", [{}, {"since": "2026-12-09T10:00:00"}, {"since": "yesterday"}])
def test_since_must_be_a_time_with_a_zone(client, auth_headers, params):
    assert client.get(SYNC, params=params, headers=auth_headers).status_code == 422


def test_deleting_the_account_still_works_with_doses(db, client, user, auth_headers, schedule, db_now):
    make_dose_log(db, schedule, db_now + timedelta(days=1))
    make_dose_log(db, schedule, db_now - timedelta(days=1), status="taken")

    assert client.delete("/api/v1/users/me", headers=auth_headers).status_code == 204
    assert db.scalars(select(SyncDeletion).where(SyncDeletion.user_id == user.id)).all() == []


def test_old_deletions_are_purged(db, user, db_now):
    old = SyncDeletion(
        user_id=user.id, entity="dose", entity_id=uuid.uuid4(), deleted_at=db_now - timedelta(days=40)
    )
    recent = SyncDeletion(
        user_id=user.id, entity="dose", entity_id=uuid.uuid4(), deleted_at=db_now - timedelta(days=1)
    )
    db.add_all([old, recent])
    db.commit()

    assert sync_service.purge_old_deletions(db) == 1
    assert [row.entity_id for row in db.scalars(select(SyncDeletion))] == [recent.entity_id]


def test_the_worker_purges_deletions_every_hour(db, monkeypatch):
    spec = next(job for job in jobs.JOBS if job.id == jobs.PURGE_SYNC_DELETIONS)
    assert spec.interval == timedelta(hours=1)
    assert jobs._purge_sync_deletions(db) == 0


# ---------------------------------------------------------------- snooze


@pytest.fixture
def due(frozen_now, db, schedule):
    return make_dose_log(db, schedule, frozen_now - mins(5))


def test_snooze_uses_the_users_snooze_minutes(frozen_now, client, auth_headers, due):
    response = client.post(f"{DOSES}/{due.id}/snooze", headers=auth_headers)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "pending"
    assert body["snooze_count"] == 1
    assert datetime.fromisoformat(body["snoozed_until"]) == frozen_now + mins(10)


def test_snooze_never_goes_past_the_window(frozen_now, client, auth_headers, due):
    body = client.post(f"{DOSES}/{due.id}/snooze", json={"minutes": 120}, headers=auth_headers).json()
    assert body["snoozed_until"] == body["window_end"]


def test_snooze_at_most_three_times(frozen_now, client, auth_headers, due):
    codes = [
        client.post(f"{DOSES}/{due.id}/snooze", json={"minutes": 1}, headers=auth_headers) for _ in range(4)
    ]
    assert [r.status_code for r in codes] == [200, 200, 200, 409]
    assert codes[-1].json()["code"] == "SNOOZE_LIMIT"


@pytest.mark.parametrize(
    ("delta", "status", "code"),
    [
        (timedelta(hours=3), "pending", "DOSE_NOT_DUE"),
        (-timedelta(hours=3), "pending", "DOSE_WINDOW_CLOSED"),
        (-mins(5), "taken", "DOSE_ALREADY_RECORDED"),
    ],
)
def test_snooze_refusals(frozen_now, db, client, auth_headers, schedule, delta, status, code):
    dose = make_dose_log(db, schedule, frozen_now + delta, status=status)
    response = client.post(f"{DOSES}/{dose.id}/snooze", headers=auth_headers)
    assert response.status_code == 409
    assert response.json()["code"] == code


@pytest.mark.parametrize("minutes", [0, 121])
def test_snooze_minutes_are_checked(frozen_now, client, auth_headers, due, minutes):
    response = client.post(f"{DOSES}/{due.id}/snooze", json={"minutes": minutes}, headers=auth_headers)
    assert response.status_code == 422


def test_the_bottle_sees_the_snooze(frozen_now, db, client, auth_headers, schedule, due):
    snoozed = client.post(f"{DOSES}/{due.id}/snooze", headers=auth_headers).json()["snoozed_until"]
    bottle = {
        "X-Device-Serial": db.get(Slot, schedule.slot_id).device.serial_number,
        "X-Device-Secret": DEVICE_SECRET,
    }
    payload = client.get("/api/v1/device-api/schedule", headers=bottle).json()

    assert [(d["dose_id"], d["snoozed_until"]) for d in payload["doses"]] == [(str(due.id), snoozed)]


# ---------------------------------------------------------------- retries and offline takes


def test_a_retried_take_is_applied_once(frozen_now, db, client, auth_headers, schedule, due):
    slot = db.get(Slot, schedule.slot_id)
    pills = slot.pills_remaining
    event = {"client_event_id": str(uuid.uuid4())}

    first = client.post(f"{DOSES}/{due.id}/take", json=event, headers=auth_headers)
    again = client.post(f"{DOSES}/{due.id}/take", json=event, headers=auth_headers)

    assert (first.status_code, again.status_code) == (200, 200)
    assert again.json() == first.json()
    db.refresh(slot)
    assert slot.pills_remaining == pills - 1


def test_a_take_without_the_event_id_is_still_refused_twice(frozen_now, client, auth_headers, due):
    assert client.post(f"{DOSES}/{due.id}/take", headers=auth_headers).status_code == 200
    assert (
        client.post(f"{DOSES}/{due.id}/take", headers=auth_headers).json()["code"] == "DOSE_ALREADY_RECORDED"
    )


@pytest.mark.parametrize("action", ["skip", "snooze"])
def test_retried_skip_and_snooze_are_applied_once(frozen_now, client, auth_headers, due, action):
    event = {"client_event_id": str(uuid.uuid4())}
    responses = [
        client.post(f"{DOSES}/{due.id}/{action}", json=event, headers=auth_headers) for _ in range(2)
    ]
    assert [r.status_code for r in responses] == [200, 200]
    assert responses[1].json()["snooze_count"] == (1 if action == "snooze" else 0)


def test_an_event_id_cannot_be_reused_on_another_dose(frozen_now, db, client, auth_headers, schedule, due):
    other = make_dose_log(db, schedule, frozen_now - mins(2) + timedelta(hours=8))
    event = {"client_event_id": str(uuid.uuid4())}
    assert client.post(f"{DOSES}/{due.id}/skip", json=event, headers=auth_headers).status_code == 200

    response = client.post(f"{DOSES}/{other.id}/skip", json=event, headers=auth_headers)
    assert response.status_code == 409
    assert response.json()["code"] == "CLIENT_EVENT_REUSED"


def test_an_offline_take_corrects_a_missed_dose(frozen_now, db, client, auth_headers, schedule):
    # Taken at 07:10 with the phone offline; the sweep marked it missed at 09:00; the app syncs at 10:00.
    dose = make_dose_log(db, schedule, frozen_now - timedelta(hours=3), status="missed")
    taken_at = frozen_now - timedelta(hours=3) + mins(10)

    response = client.post(
        f"{DOSES}/{dose.id}/take", json={"taken_at": taken_at.isoformat()}, headers=auth_headers
    )

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "taken"
    assert datetime.fromisoformat(response.json()["taken_at"]) == taken_at


@pytest.mark.parametrize(
    ("taken_at", "status", "code"),
    [
        (lambda now: now + timedelta(hours=1), 400, "TAKEN_AT_IN_FUTURE"),
        (lambda now: now - timedelta(days=8), 400, "TAKEN_AT_TOO_OLD"),
        (lambda now: now.replace(tzinfo=None), 422, None),
    ],
)
def test_offline_take_time_is_checked(frozen_now, client, auth_headers, due, taken_at, status, code):
    response = client.post(
        f"{DOSES}/{due.id}/take", json={"taken_at": taken_at(frozen_now).isoformat()}, headers=auth_headers
    )
    assert response.status_code == status
    if code:
        assert response.json()["code"] == code


def test_a_slightly_fast_phone_clock_counts_as_now(frozen_now, client, auth_headers, due):
    taken_at = frozen_now + mins(2)
    body = client.post(
        f"{DOSES}/{due.id}/take", json={"taken_at": taken_at.isoformat()}, headers=auth_headers
    ).json()
    assert datetime.fromisoformat(body["taken_at"]) == frozen_now.astimezone(UTC)
