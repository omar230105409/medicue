"""Notifications: the service (plan 6.6 dedup keys) and the /notifications API."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import delete, event, func, select
from sqlalchemy.orm import Session

from app.database import engine
from app.main import app
from app.models import Caregiver, Device, Notification, Slot, User, UserSettings
from app.routers import notifications as notifications_router
from app.services import notification_service
from tests.conftest import make_user
from tests.factories import make_device, make_dose_log, make_medicine, make_slot_schedule, put_in_slot

NOTIFICATIONS = "/api/v1/notifications"


@pytest.fixture(scope="module", autouse=True)
def notification_routes():
    """Mount the notifications router if main.py doesn't yet (a no-op once it does)."""
    if not any(getattr(route, "path", None) == NOTIFICATIONS for route in app.routes):
        app.include_router(notifications_router.router, prefix="/api/v1")


# ---------------------------------------------------------------- helpers


def all_notifications(db: Session) -> list[Notification]:
    return list(db.scalars(select(Notification).order_by(Notification.id)))


def count_notifications(db: Session) -> int:
    return db.scalar(select(func.count()).select_from(Notification))


def link(db: Session, patient: User, caregiver: User, notify_on_missed: bool = True) -> None:
    db.add(Caregiver(patient_id=patient.id, caregiver_id=caregiver.id, notify_on_missed=notify_on_missed))
    db.commit()


def stocked_slot(db: Session, owner: User | None, pills: int, serial: str = "MC-NOTE-0001") -> Slot:
    """Slot 1 of a new bottle owned by `owner`, holding `pills` of a medicine."""
    device = make_device(db, owner=owner, serial=serial, slots=1)
    medicine_owner = owner or make_user(db, email="medicine-owner@example.com")
    medicine = make_medicine(db, medicine_owner, name="Concor")
    return put_in_slot(db, device.slots[0], medicine, pills=pills)


def set_low_supply(db: Session, user: User, pills: int) -> None:
    db.refresh(user)
    user.settings.low_supply_pills = pills
    db.commit()


def add_note(
    db: Session,
    user: User,
    key: str,
    created_at: datetime,
    read_at: datetime | None = None,
    type: str = "dose_missed",
) -> Notification:
    note = Notification(id=key, user_id=user.id, type=type, created_at=created_at, read_at=read_at)
    db.add(note)
    db.commit()
    return note


def device_seen(db: Session, owner: User | None, serial: str, last_seen_at: datetime | None) -> Device:
    device = make_device(db, owner=owner, serial=serial, slots=1)
    device.last_seen_at = last_seen_at
    db.commit()
    return device


# ---------------------------------------------------------------- create_notification


def test_create_notification_dedups_on_key(frozen_now, db: Session, user: User) -> None:
    kwargs = {"key": "device_offline:abc:2026-11-26", "user_id": user.id, "type": "device_offline"}
    assert notification_service.create_notification(db, **kwargs) is True
    assert notification_service.create_notification(db, **kwargs) is False
    [note] = all_notifications(db)
    assert (note.id, note.user_id, note.type) == ("device_offline:abc:2026-11-26", user.id, "device_offline")
    assert note.created_at == frozen_now
    assert note.read_at is None
    assert (note.medicine_name, note.slot_number, note.scheduled_at, note.patient_id) == (
        None,
        None,
        None,
        None,
    )


def test_create_notification_stores_details(frozen_now, db: Session, user: User) -> None:
    caregiver = make_user(db, email="carer@example.com", role=2)
    assert notification_service.create_notification(
        db,
        key="caregiver_missed:x:y",
        user_id=caregiver.id,
        type="caregiver_missed",
        medicine_name="Concor",
        slot_number=2,
        scheduled_at=frozen_now,
        patient_id=user.id,
    )
    [note] = all_notifications(db)
    assert (note.medicine_name, note.slot_number, note.scheduled_at, note.patient_id) == (
        "Concor",
        2,
        frozen_now,
        user.id,
    )


# ---------------------------------------------------------------- notify_dose_missed


def test_notify_dose_missed_with_no_doses(db: Session) -> None:
    assert notification_service.notify_dose_missed(db, []) == 0
    assert count_notifications(db) == 0


def test_notify_dose_missed_patient_only_without_caregivers(frozen_now, db: Session, user: User) -> None:
    schedule = make_slot_schedule(db, user, name="Panadol")
    dose = make_dose_log(db, schedule, frozen_now - timedelta(hours=2), status="missed")
    assert notification_service.notify_dose_missed(db, [dose]) == 1
    [note] = all_notifications(db)
    assert (note.id, note.user_id, note.type, note.patient_id) == (
        f"dose_missed:{dose.id}",
        user.id,
        "dose_missed",
        None,
    )
    assert (note.medicine_name, note.slot_number, note.scheduled_at) == ("Panadol", 1, dose.scheduled_at)


def test_notify_dose_missed_many_patients_and_caregivers(frozen_now, db: Session) -> None:
    alice = make_user(db, email="alice@example.com")
    bob = make_user(db, email="bob@example.com")
    shared = make_user(db, email="shared@example.com", role=2)  # cares for both
    quiet = make_user(db, email="quiet@example.com", role=2)  # notify_on_missed = false
    bobs_only = make_user(db, email="bobs@example.com", role=2)
    link(db, alice, shared)
    link(db, alice, quiet, notify_on_missed=False)
    link(db, bob, shared)
    link(db, bob, bobs_only)

    alice_schedule = make_slot_schedule(db, alice, serial="MC-NOTE-A", name="Concor")
    bob_schedule = make_slot_schedule(db, bob, serial="MC-NOTE-B", name="Glucophage")
    a1 = make_dose_log(db, alice_schedule, frozen_now - timedelta(hours=3), status="missed")
    a2 = make_dose_log(db, alice_schedule, frozen_now - timedelta(hours=2), status="missed")
    b1 = make_dose_log(db, bob_schedule, frozen_now - timedelta(hours=2), status="missed")
    doses = [a1, a2, b1]
    for dose in doses:  # loaded up front, as mark_missed_doses hands them over
        _ = dose.schedule.medicine.name, dose.schedule.slot.slot_number

    caregiver_queries: list[str] = []

    def spy(conn, cursor, statement, *args) -> None:
        if "FROM caregivers" in statement:
            caregiver_queries.append(statement)

    event.listen(engine, "before_cursor_execute", spy)
    try:
        # alice: 2 doses x (patient + shared); bob: 1 dose x (patient + shared + bobs_only)
        assert notification_service.notify_dose_missed(db, doses) == 7
    finally:
        event.remove(engine, "before_cursor_execute", spy)
    assert len(caregiver_queries) == 1

    ids = {note.id for note in all_notifications(db)}
    assert ids == {
        f"dose_missed:{a1.id}",
        f"dose_missed:{a2.id}",
        f"dose_missed:{b1.id}",
        f"caregiver_missed:{a1.id}:{shared.id}",
        f"caregiver_missed:{a2.id}:{shared.id}",
        f"caregiver_missed:{b1.id}:{shared.id}",
        f"caregiver_missed:{b1.id}:{bobs_only.id}",
    }
    assert db.scalar(select(func.count()).where(Notification.user_id == quiet.id)) == 0
    note = db.get(Notification, f"caregiver_missed:{b1.id}:{bobs_only.id}")
    assert (note.user_id, note.type, note.patient_id) == (bobs_only.id, "caregiver_missed", bob.id)
    assert (note.medicine_name, note.slot_number, note.scheduled_at) == ("Glucophage", 1, b1.scheduled_at)

    # Running again (a repeated job) inserts nothing.
    assert notification_service.notify_dose_missed(db, doses) == 0
    assert count_notifications(db) == 7


# ---------------------------------------------------------------- notify_low_supply


@pytest.mark.parametrize(("pills", "expected"), [(0, True), (4, True), (5, True), (6, False)])
def test_low_supply_default_threshold(
    frozen_now, db: Session, user: User, pills: int, expected: bool
) -> None:
    slot = stocked_slot(db, user, pills)
    assert notification_service.notify_low_supply(db, slot) is expected
    assert count_notifications(db) == int(expected)


def test_low_supply_notification_fields(frozen_now, db: Session) -> None:
    owner = make_user(db, timezone="Africa/Cairo")
    slot = stocked_slot(db, owner, 3)
    assert notification_service.notify_low_supply(db, slot) is True
    [note] = all_notifications(db)
    assert (note.id, note.user_id, note.type) == (f"low_supply:{slot.id}:2026-11-26", owner.id, "low_supply")
    assert (note.medicine_name, note.slot_number, note.scheduled_at, note.patient_id) == (
        "Concor",
        1,
        None,
        None,
    )


@pytest.mark.parametrize(("pills", "expected"), [(10, True), (11, False)])
def test_low_supply_uses_owner_setting(
    frozen_now, db: Session, user: User, pills: int, expected: bool
) -> None:
    set_low_supply(db, user, 10)
    slot = stocked_slot(db, user, pills)
    assert notification_service.notify_low_supply(db, slot) is expected


@pytest.mark.parametrize(("pills", "expected"), [(5, True), (6, False)])
def test_low_supply_without_settings_row_defaults_to_5(
    frozen_now, db: Session, user: User, pills: int, expected: bool
) -> None:
    db.execute(delete(UserSettings).where(UserSettings.user_id == user.id))
    db.commit()
    slot = stocked_slot(db, user, pills)
    assert notification_service.notify_low_supply(db, slot) is expected


def test_low_supply_empty_slot_never_notifies(frozen_now, db: Session, user: User) -> None:
    device = make_device(db, owner=user, serial="MC-NOTE-EMPTY", slots=1)
    slot = device.slots[0]
    assert slot.medicine_id is None and slot.pills_remaining == 0
    assert notification_service.notify_low_supply(db, slot) is False
    assert count_notifications(db) == 0


def test_low_supply_unowned_bottle_never_notifies(frozen_now, db: Session) -> None:
    slot = stocked_slot(db, None, 1)
    assert notification_service.notify_low_supply(db, slot) is False
    assert count_notifications(db) == 0


def test_low_supply_once_per_local_day(db: Session) -> None:
    owner = make_user(db, timezone="Africa/Cairo")  # UTC+2 in November
    slot = stocked_slot(db, owner, 2)
    late_evening = datetime(2026, 11, 26, 21, 30, tzinfo=UTC)  # 23:30 on the 26th in Cairo
    after_midnight = datetime(2026, 11, 26, 22, 30, tzinfo=UTC)  # 00:30 on the 27th in Cairo, still 26th UTC
    assert notification_service.notify_low_supply(db, slot, now=late_evening) is True
    assert notification_service.notify_low_supply(db, slot, now=late_evening + timedelta(minutes=20)) is False
    assert notification_service.notify_low_supply(db, slot, now=after_midnight) is True
    assert {note.id for note in all_notifications(db)} == {
        f"low_supply:{slot.id}:2026-11-26",
        f"low_supply:{slot.id}:2026-11-27",
    }


def test_low_supply_is_quiet_the_day_of_a_strip_reminder_and_the_day_after(db: Session) -> None:
    owner = make_user(db, timezone="Africa/Cairo")  # UTC+2 in November
    schedule = make_slot_schedule(db, owner, name="Concor", pills_in_slot=1)
    other = stocked_slot(db, owner, 1)
    late_evening = datetime(2026, 11, 26, 21, 30, tzinfo=UTC)  # 23:30 on the 26th in Cairo
    strip = f"low_supply:strip:{schedule.slot.id}:2026-11-26"
    assert notification_service.notify_new_strip(db, schedule.slot, 0, now=late_evening) is True
    assert notification_service.notify_new_strip(db, schedule.slot, 0, now=late_evening) is False

    for later in (timedelta(0), timedelta(hours=1), timedelta(days=1)):  # the 26th, then the 27th twice
        assert notification_service.notify_low_supply(db, schedule.slot, now=late_evening + later) is False
    assert notification_service.notify_low_supply(db, other, now=late_evening) is True  # another slot
    assert {note.id for note in all_notifications(db)} == {strip, f"low_supply:{other.id}:2026-11-26"}

    after = late_evening + timedelta(days=1, hours=1)  # 00:30 on the 28th
    assert notification_service.notify_low_supply(db, schedule.slot, now=after) is True
    assert db.get(Notification, f"low_supply:{schedule.slot.id}:2026-11-28").details is None


# ---------------------------------------------------------------- notify_devices_offline


def test_devices_offline(frozen_now, db: Session) -> None:
    owner = make_user(db, timezone="Africa/Cairo")
    stranger = make_user(db, email="stranger@example.com")
    gone = device_seen(db, owner, "MC-OFF-31", frozen_now - timedelta(minutes=31))
    device_seen(db, owner, "MC-OFF-30", frozen_now - timedelta(minutes=30))
    device_seen(db, stranger, "MC-OFF-29", frozen_now - timedelta(minutes=29))
    device_seen(db, owner, "MC-OFF-NEVER", None)
    device_seen(db, None, "MC-OFF-UNPAIRED", frozen_now - timedelta(hours=2))

    assert notification_service.notify_devices_offline(db) == 1
    [note] = all_notifications(db)
    assert (note.id, note.user_id, note.type) == (
        f"device_offline:{gone.id}:2026-11-26",
        owner.id,
        "device_offline",
    )
    assert (note.medicine_name, note.slot_number, note.scheduled_at, note.patient_id) == (
        None,
        None,
        None,
        None,
    )

    assert notification_service.notify_devices_offline(db) == 0  # once per local day
    # Later the same day the 30/29-min bottles are stale too; the first one is not reported again.
    assert notification_service.notify_devices_offline(db, now=frozen_now + timedelta(hours=5)) == 2
    assert {note.user_id for note in all_notifications(db)} == {owner.id, stranger.id}
    assert count_notifications(db) == 3


def test_devices_offline_again_on_the_next_local_day(db: Session) -> None:
    owner = make_user(db, timezone="Africa/Cairo")
    last_seen = datetime(2026, 11, 26, 20, 0, tzinfo=UTC)  # 22:00 Cairo
    device = device_seen(db, owner, "MC-OFF-DAYS", last_seen)
    assert (
        notification_service.notify_devices_offline(db, now=datetime(2026, 11, 26, 21, 50, tzinfo=UTC)) == 1
    )
    assert (
        notification_service.notify_devices_offline(db, now=datetime(2026, 11, 26, 21, 59, tzinfo=UTC)) == 0
    )
    # 00:10 on the 27th in Cairo (still the 26th in UTC): a new local day.
    assert (
        notification_service.notify_devices_offline(db, now=datetime(2026, 11, 26, 22, 10, tzinfo=UTC)) == 1
    )
    assert {note.id for note in all_notifications(db)} == {
        f"device_offline:{device.id}:2026-11-26",
        f"device_offline:{device.id}:2026-11-27",
    }


def test_devices_offline_with_no_candidates(frozen_now, db: Session) -> None:
    assert notification_service.notify_devices_offline(db) == 0


# ---------------------------------------------------------------- reading (service)


def test_list_notifications_accepts_naive_before_as_utc(frozen_now, db: Session, user: User) -> None:
    add_note(db, user, "n:old", frozen_now - timedelta(hours=2))
    add_note(db, user, "n:new", frozen_now - timedelta(hours=1))
    naive = (frozen_now - timedelta(minutes=90)).replace(tzinfo=None)
    assert [n.id for n in notification_service.list_notifications(db, user.id, before=naive)] == ["n:old"]


def test_mark_all_read_service_only_touches_unread_of_user(frozen_now, db: Session, user: User) -> None:
    other = make_user(db, email="other@example.com")
    earlier = frozen_now - timedelta(days=1)
    add_note(db, user, "n:1", frozen_now - timedelta(hours=1))
    add_note(db, user, "n:2", frozen_now - timedelta(hours=2), read_at=earlier)
    add_note(db, other, "n:3", frozen_now - timedelta(hours=3))
    assert notification_service.mark_all_read(db, user.id) == 1
    assert db.get(Notification, "n:1").read_at == frozen_now
    assert db.get(Notification, "n:2").read_at == earlier
    assert db.get(Notification, "n:3").read_at is None


# ---------------------------------------------------------------- API


@pytest.fixture
def feed(frozen_now, db: Session, user: User) -> dict[str, Notification]:
    """Three notifications for `user` (one read) and one for someone else."""
    other = make_user(db, email="other@example.com")
    return {
        "newest": add_note(db, user, "dose_missed:newest", frozen_now - timedelta(hours=1)),
        "middle": add_note(
            db,
            user,
            "low_supply:middle:2026-11-26",
            frozen_now - timedelta(hours=2),
            read_at=frozen_now - timedelta(minutes=90),
            type="low_supply",
        ),
        "oldest": add_note(db, user, "device_offline:oldest:2026-11-26", frozen_now - timedelta(hours=3)),
        "foreign": add_note(db, other, "dose_missed:foreign", frozen_now - timedelta(minutes=30)),
    }


def ids(response) -> list[str]:
    assert response.status_code == 200, response.text
    return [item["id"] for item in response.json()]


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", NOTIFICATIONS),
        ("get", f"{NOTIFICATIONS}/unread-count"),
        ("post", f"{NOTIFICATIONS}/read-all"),
        ("post", f"{NOTIFICATIONS}/dose_missed:x/read"),
    ],
)
def test_login_required(client, method: str, path: str) -> None:
    response = client.request(method.upper(), path)
    assert response.status_code == 401
    assert response.json()["code"] == "NOT_AUTHENTICATED"


def test_list_newest_first_only_mine(frozen_now, client, auth_headers, feed, user: User) -> None:
    response = client.get(NOTIFICATIONS, headers=auth_headers)
    assert ids(response) == [
        "dose_missed:newest",
        "low_supply:middle:2026-11-26",
        "device_offline:oldest:2026-11-26",
    ]
    first = response.json()[0]
    assert set(first) == {
        "id",
        "user_id",
        "type",
        "created_at",
        "read_at",
        "medicine_name",
        "slot_number",
        "scheduled_at",
        "patient_id",
        "details",
        "message",
    }
    assert first["user_id"] == str(user.id)
    assert first["type"] == "dose_missed"
    assert datetime.fromisoformat(first["created_at"]) == frozen_now - timedelta(hours=1)
    assert first["read_at"] is None
    assert datetime.fromisoformat(response.json()[1]["read_at"]) == frozen_now - timedelta(minutes=90)


def test_list_unread_only(frozen_now, client, auth_headers, feed) -> None:
    response = client.get(NOTIFICATIONS, params={"unread_only": "true"}, headers=auth_headers)
    assert ids(response) == ["dose_missed:newest", "device_offline:oldest:2026-11-26"]


def test_list_limit_and_before_cursor(frozen_now, client, auth_headers, feed) -> None:
    page = client.get(NOTIFICATIONS, params={"limit": 2}, headers=auth_headers)
    assert ids(page) == ["dose_missed:newest", "low_supply:middle:2026-11-26"]
    cursor = page.json()[-1]["created_at"]
    rest = client.get(NOTIFICATIONS, params={"limit": 2, "before": cursor}, headers=auth_headers)
    assert ids(rest) == ["device_offline:oldest:2026-11-26"]
    last = client.get(NOTIFICATIONS, params={"before": rest.json()[-1]["created_at"]}, headers=auth_headers)
    assert ids(last) == []


def test_list_before_with_offset_and_unread_combined(frozen_now, client, auth_headers, feed) -> None:
    # 09:30+02:00 == 07:30Z: only items created before it, unread only.
    response = client.get(
        NOTIFICATIONS,
        params={"before": "2026-11-26T09:30:00+02:00", "unread_only": "true"},
        headers=auth_headers,
    )
    assert ids(response) == ["device_offline:oldest:2026-11-26"]


@pytest.mark.parametrize("params", [{"limit": 0}, {"limit": 101}, {"before": "yesterday"}])
def test_list_rejects_bad_params(frozen_now, client, auth_headers, params) -> None:
    response = client.get(NOTIFICATIONS, params=params, headers=auth_headers)
    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"


def test_list_limit_bounds_accepted(frozen_now, client, auth_headers, feed) -> None:
    assert len(ids(client.get(NOTIFICATIONS, params={"limit": 1}, headers=auth_headers))) == 1
    assert len(ids(client.get(NOTIFICATIONS, params={"limit": 100}, headers=auth_headers))) == 3


def test_unread_count(frozen_now, client, auth_headers, feed) -> None:
    response = client.get(f"{NOTIFICATIONS}/unread-count", headers=auth_headers)
    assert response.status_code == 200
    assert response.json() == {"unread": 2}


def test_unread_count_empty(frozen_now, client, auth_headers) -> None:
    assert client.get(f"{NOTIFICATIONS}/unread-count", headers=auth_headers).json() == {"unread": 0}


def test_mark_read_by_id_with_colons(frozen_now, client, auth_headers, feed, db: Session) -> None:
    response = client.post(f"{NOTIFICATIONS}/device_offline:oldest:2026-11-26/read", headers=auth_headers)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["id"] == "device_offline:oldest:2026-11-26"
    assert datetime.fromisoformat(body["read_at"]) == frozen_now
    assert db.get(Notification, "device_offline:oldest:2026-11-26").read_at == frozen_now
    assert client.get(f"{NOTIFICATIONS}/unread-count", headers=auth_headers).json() == {"unread": 1}


def test_mark_read_is_idempotent(frozen_now, client, auth_headers, feed) -> None:
    original = frozen_now - timedelta(minutes=90)
    for _ in range(2):
        response = client.post(f"{NOTIFICATIONS}/low_supply:middle:2026-11-26/read", headers=auth_headers)
        assert response.status_code == 200
        assert datetime.fromisoformat(response.json()["read_at"]) == original


@pytest.mark.parametrize("notification_id", ["dose_missed:foreign", "dose_missed:does-not-exist"])
def test_mark_read_other_users_or_unknown_is_404(
    frozen_now, client, auth_headers, feed, db: Session, notification_id: str
) -> None:
    response = client.post(f"{NOTIFICATIONS}/{notification_id}/read", headers=auth_headers)
    assert response.status_code == 404
    assert response.json()["code"] == "NOTIFICATION_NOT_FOUND"
    assert db.get(Notification, "dose_missed:foreign").read_at is None


def test_read_all(frozen_now, client, auth_headers, feed, db: Session) -> None:
    response = client.post(f"{NOTIFICATIONS}/read-all", headers=auth_headers)
    assert response.status_code == 200
    assert response.json() == {"marked": 2}
    assert client.get(f"{NOTIFICATIONS}/unread-count", headers=auth_headers).json() == {"unread": 0}
    assert db.get(Notification, "dose_missed:newest").read_at == frozen_now
    assert db.get(Notification, "low_supply:middle:2026-11-26").read_at == frozen_now - timedelta(minutes=90)
    assert db.get(Notification, "dose_missed:foreign").read_at is None
    assert client.post(f"{NOTIFICATIONS}/read-all", headers=auth_headers).json() == {"marked": 0}


# ---------------------------------------------------------------- camera notification texts


@pytest.mark.parametrize(
    ("type", "medicine", "slot", "patient", "expected"),
    [
        ("dose_unconfirmed", "Glucophage", 1, None, "Did you take your Glucophage? Tap to confirm."),
        (
            "wrong_slot",
            "Concor",
            2,
            None,
            "You took Concor from slot 2, but it isn't due now. Check which medicine is due.",
        ),
        (
            "strip_unreadable",
            "Glucophage",
            1,
            None,
            "Turn the Glucophage strip in slot 1 bubbles up, then close the drawer.",
        ),
        ("possible_double_dose", "Concor", 2, None, "More Concor than one dose left the bottle. "),
        (
            "possible_double_dose",
            "Concor",
            2,
            "patient",
            "Your patient may have taken a double dose of Concor.",
        ),
        ("dose_missed", None, None, None, "You missed your medicine."),
        ("low_supply", "Concor", None, None, "Concor is running low. Refill soon."),
        ("dose_due", "Concor", 3, None, "It's time to take Concor in slot 3."),
        ("caregiver_missed", "Concor", 3, "patient", "Your patient missed Concor."),
        ("device_offline", None, None, None, "Your MediCue bottle is offline."),
        ("something_new", None, None, None, "New notification."),
    ],
)
def test_describe(type, medicine, slot, patient, expected) -> None:
    import uuid

    patient_id = uuid.uuid4() if patient else None
    assert notification_service.describe(type, medicine, slot, patient_id).startswith(expected)


@pytest.mark.parametrize(
    ("details", "expected"),
    [
        (
            {"due_medicine_name": "Glucophage", "due_slot_number": 1},
            "You took Concor from slot 2, but Glucophage in slot 1 is due.",
        ),
        (None, "You took Concor from slot 2, but it isn't due now. Check which medicine is due."),
        ({}, "You took Concor from slot 2, but it isn't due now. Check which medicine is due."),
        ({"due_medicine_name": "Glucophage"}, "You took Concor from slot 2, but it isn't due now."),
    ],
)
def test_describe_wrong_slot_names_the_due_medicine(details, expected) -> None:
    assert notification_service.describe("wrong_slot", "Concor", 2, None, details).startswith(expected)


@pytest.mark.parametrize(
    ("details", "expected"),
    [
        (
            {"reason": "strip_empty", "pills_seen": 0},
            "Slot 2 looks empty. Please check it and add a new strip of Concor.",
        ),
        (
            {"reason": "strip_last_pill", "pills_seen": 1},
            "Slot 2 looks like it has only one pill left. "
            "Please check it and add a new strip of Concor soon.",
        ),
        ({"reason": "something_new"}, "Concor is running low in slot 2. Refill soon."),
        (None, "Concor is running low in slot 2. Refill soon."),
    ],
)
def test_describe_low_supply_uses_the_reason(details, expected) -> None:
    assert notification_service.describe("low_supply", "Concor", 2, None, details) == expected


def test_feed_includes_the_message(frozen_now, client, db, auth_headers, user: User) -> None:
    notification_service.create_notification(
        db, key="wrong_slot:snap:2", user_id=user.id, type="wrong_slot", medicine_name="Concor", slot_number=2
    )
    db.commit()
    [note] = client.get(NOTIFICATIONS, headers=auth_headers).json()
    assert note["message"].startswith("You took Concor from slot 2")
    assert note["details"] is None


def test_feed_message_uses_the_details(frozen_now, client, db, auth_headers, user: User) -> None:
    details = {"due_medicine_name": "Glucophage", "due_slot_number": 1}
    notification_service.create_notification(
        db,
        key="wrong_slot:snap:2",
        user_id=user.id,
        type="wrong_slot",
        medicine_name="Concor",
        slot_number=2,
        details=details,
    )
    db.commit()
    [note] = client.get(NOTIFICATIONS, headers=auth_headers).json()
    assert note["message"] == "You took Concor from slot 2, but Glucophage in slot 1 is due."
    assert note["details"] == details


def test_mark_key_read_only_touches_unread(frozen_now, db, user: User) -> None:
    add_note(db, user, "dose_unconfirmed:a", frozen_now)
    notification_service.mark_key_read(db, "dose_unconfirmed:a")
    notification_service.mark_key_read(db, "dose_unconfirmed:missing")
    db.expire_all()
    assert db.get(Notification, "dose_unconfirmed:a").read_at is not None
