"""Camera decision rules (app/services/camera_service.py) and the drawer rule (event_service).

The computer-vision code and the photo storage are replaced by fakes: each test says what the camera
"sees" per slot, then runs process_snapshot on a photo taken after the drawer closed.
"""

import itertools
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

import pytest
import time_machine
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app import storage
from app.config import settings
from app.models import (
    CameraReading,
    Device,
    DeviceSnapshot,
    DoseLog,
    Notification,
    ScheduleEvent,
    Slot,
    User,
)
from app.schemas.device_api import DeviceEventIn
from app.schemas.notification import NotificationOut
from app.services import camera_service, event_service
from computer_vision.runtime.types import PhotoReading, SlotReading
from tests.conftest import FROZEN_NOW, make_user
from tests.factories import make_device, make_dose_log, make_link, make_medicine, make_schedule, put_in_slot

_captures = itertools.count(1)


def utc(hour: int, minute: int = 0, second: int = 0) -> datetime:
    return datetime(2026, 11, 26, hour, minute, second, tzinfo=UTC)


class FakeStorage:
    def get(self, key: str) -> bytes:
        return b"\xff\xd8\xff" + key.encode()


@dataclass
class Camera:
    """What the fake camera sees, per storage key."""

    photos: dict[str, PhotoReading]

    def sees(self, key: str, slots: dict[int, tuple], aligned: bool = True, error: str | None = None) -> None:
        readings = [
            SlotReading(
                slot_number=number,
                pills_left=values[0],
                pockets_used=None if values[0] is None else max(0, 10 - values[0]),
                strip_side=values[2] if len(values) > 2 else "front",
                confidence=values[1],
            )
            for number, values in slots.items()
        ]
        self.photos[key] = PhotoReading(
            model_version="fake-1", aligned=aligned, slots=readings if aligned else [], error=error
        )


@pytest.fixture
def camera(monkeypatch: pytest.MonkeyPatch) -> Camera:
    return fake_camera(monkeypatch)


def fake_camera(monkeypatch: pytest.MonkeyPatch) -> Camera:
    """CAMERA_MODE=on with a fake vision runtime and storage."""
    fake = Camera(photos={})
    monkeypatch.setattr(settings, "camera_mode", "on")
    monkeypatch.setattr(storage, "get_storage", lambda: FakeStorage())
    monkeypatch.setattr(camera_service, "_counters", {})
    monkeypatch.setattr(camera_service, "get_counter", lambda name, path: object())
    monkeypatch.setattr(
        camera_service,
        "read_photo",
        lambda jpeg, hardware, counter, positions=None: fake.photos[jpeg[3:].decode()],
    )
    return fake


@dataclass
class Bottle:
    user: User
    device: Device
    slot1: Slot  # Glucophage, due at 09:55 (now is 10:00)
    slot2: Slot  # Concor, due at 14:00
    due: DoseLog  # the Glucophage dose
    later: DoseLog  # the Concor dose


def make_bottle(
    db: Session, user: User, per_dose: int = 1, concor_at: str = "14:00", slots: int = 2
) -> Bottle:
    user.photo_consent_at = FROZEN_NOW
    db.commit()
    device = make_device(db, owner=user, serial="MC-CAM-0001", slots=slots)
    slot1, slot2 = sorted(device.slots, key=lambda slot: slot.slot_number)[:2]
    glucophage = make_medicine(db, user, name="Glucophage", pills=per_dose)
    concor = make_medicine(db, user, name="Concor")
    put_in_slot(db, slot1, glucophage, pills=10)
    put_in_slot(db, slot2, concor, pills=10)
    due = make_dose_log(db, make_schedule(db, glucophage, slot1, times=["09:55"]), utc(9, 55))
    later_schedule = make_schedule(db, concor, slot2, times=[concor_at])
    hour, minute = (int(part) for part in concor_at.split(":"))
    later = make_dose_log(db, later_schedule, utc(hour, minute))
    return Bottle(user, device, slot1, slot2, due, later)


@pytest.fixture
def bottle(frozen_now, db: Session, user: User) -> Bottle:
    return make_bottle(db, user)


def snapshot(db: Session, device: Device, captured_at: datetime, **extra) -> DeviceSnapshot:
    number = next(_captures)
    values = {
        "device_id": device.id,
        "user_id": device.owner_id,
        "capture_id": f"cap-{number}",
        "captured_at": captured_at,
        "trigger": "drawer_closed",
        "storage_key": f"photos/{number}.jpg",
        "size_bytes": 100,
        "sha256": "0" * 64,
        **extra,
    }
    row = DeviceSnapshot(**values)
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def baseline(db: Session, device: Device, counts: dict[int, int], at: datetime = utc(8)) -> DeviceSnapshot:
    """An earlier, already-read photo with these pill counts."""
    photo = snapshot(db, device, at, status="done")
    for number, pills in counts.items():
        db.add(
            CameraReading(
                snapshot_id=photo.id,
                device_id=device.id,
                slot_number=number,
                pills_left=pills,
                pockets_used=max(0, 10 - pills),
                strip_side="front",
                confidence=0.95,
                model_version="fake-1",
            )
        )
    db.commit()
    return photo


def open_drawer(db: Session, device: Device, at: datetime = utc(9, 58)):
    result = event_service.ingest_events(db, device, [DeviceEventIn(type="drawer_opened", occurred_at=at)])
    db.commit()
    return result


def take_photo(
    db: Session, camera: Camera, device: Device, slots: dict[int, tuple], at: datetime = utc(9, 59), **kw
) -> DeviceSnapshot:
    photo = snapshot(db, device, at)
    camera.sees(photo.storage_key, slots, **kw)
    camera_service.process_snapshot(db, photo)
    db.commit()
    db.expire_all()
    return photo


def events(db: Session, *types: str) -> list[ScheduleEvent]:
    query = select(ScheduleEvent).order_by(ScheduleEvent.occurred_at, ScheduleEvent.slot_number)
    if types:
        query = query.where(ScheduleEvent.type.in_(types))
    return list(db.scalars(query))


def notes(db: Session) -> dict[str, Notification]:
    return {note.id: note for note in db.scalars(select(Notification))}


def fresh(db: Session, model, row):
    db.expire_all()
    return db.get(model, row.id)


# ---------------------------------------------------------------- rules 1-7 (CAMERA_MODE=on)


def test_counts_from_before_the_slots_were_marked_again_do_not_compare(bottle, db, camera):
    """Marked the wrong way round at first, "slot 1" was another slot: 10 and then 9 is no pill taken."""
    baseline(db, bottle.device, {1: 10, 2: 10})
    bottle.device.slot_positions = {"edges": [], "guards": {}, "set_at": "2100-01-01T00:00:00+00:00"}
    db.commit()
    open_drawer(db, bottle.device)
    take_photo(db, camera, bottle.device, {1: (9, 0.95), 2: (10, 0.97)})
    assert events(db, "pill_removed") == []
    assert fresh(db, DoseLog, bottle.due).verified_by != "camera"


def test_rule1_exact_dose_seen_is_taken_by_camera(bottle, db, camera):
    baseline(db, bottle.device, {1: 10, 2: 10})
    assert open_drawer(db, bottle.device).matched_dose_ids == []  # waits for the photo
    assert fresh(db, DoseLog, bottle.due).status == "pending"

    photo = take_photo(db, camera, bottle.device, {1: (9, 0.95), 2: (10, 0.97)})

    dose = fresh(db, DoseLog, bottle.due)
    assert (dose.status, dose.source, dose.verified_by) == ("taken", "device", "camera")
    assert (dose.confidence, dose.needs_confirmation, dose.taken_at) == (0.95, False, utc(9, 58))
    [removed] = events(db, "pill_removed")
    reading = db.scalar(
        select(CameraReading).where(CameraReading.snapshot_id == photo.id, CameraReading.slot_number == 1)
    )
    assert (removed.slot_number, removed.matched_dose_id, removed.schedule_id) == (
        1,
        dose.id,
        dose.schedule_id,
    )
    assert (removed.pills_seen, removed.confidence, removed.reading_id) == (9, 0.95, reading.id)
    assert removed.occurred_at == utc(9, 59)
    assert fresh(db, Slot, bottle.slot1).pills_remaining == 9  # the camera's count, not 10 - 1 again
    assert fresh(db, DeviceSnapshot, photo).status == "done"
    assert notes(db) == {}
    assert fresh(db, DoseLog, bottle.later).status == "pending"


def test_rule2_fewer_pills_than_a_dose_asks_the_patient(frozen_now, db, user, camera):
    bottle = make_bottle(db, user, per_dose=2)
    baseline(db, bottle.device, {1: 10, 2: 10})
    open_drawer(db, bottle.device)
    take_photo(db, camera, bottle.device, {1: (9, 0.95), 2: (10, 0.95)})

    dose = fresh(db, DoseLog, bottle.due)
    assert (dose.status, dose.verified_by, dose.needs_confirmation) == ("taken", "camera", True)
    note = notes(db)[f"dose_unconfirmed:{dose.id}"]
    assert (note.type, note.user_id, note.medicine_name, note.slot_number) == (
        "dose_unconfirmed",
        user.id,
        "Glucophage",
        1,
    )
    assert events(db, "pill_removed")[0].matched_dose_id == dose.id


def test_rule2_exact_dose_with_low_confidence_asks_the_patient(bottle, db, camera):
    baseline(db, bottle.device, {1: 10})
    open_drawer(db, bottle.device)
    take_photo(db, camera, bottle.device, {1: (9, 0.6)})

    dose = fresh(db, DoseLog, bottle.due)
    assert (dose.status, dose.verified_by, dose.confidence, dose.needs_confirmation) == (
        "taken",
        "camera",
        0.6,
        True,
    )
    assert f"dose_unconfirmed:{dose.id}" in notes(db)
    assert fresh(db, Slot, bottle.slot1).pills_remaining == 10  # an unsure count is not stored


def test_rule3_nothing_taken_keeps_the_dose_pending(bottle, db, camera):
    baseline(db, bottle.device, {1: 10})
    open_drawer(db, bottle.device)
    take_photo(db, camera, bottle.device, {1: (10, 0.95)})

    assert fresh(db, DoseLog, bottle.due).status == "pending"
    [seen] = events(db, "intake_not_seen")
    assert (seen.slot_number, seen.matched_dose_id, seen.schedule_id) == (1, None, bottle.due.schedule_id)
    assert events(db, "pill_removed", "camera_error") == []
    assert notes(db) == {}


def test_rule3_strip_only_turned_over_is_not_a_take(bottle, db, camera):
    baseline(db, bottle.device, {1: 10})  # front side up
    open_drawer(db, bottle.device)
    take_photo(db, camera, bottle.device, {1: (10, 0.92, "back")})

    assert fresh(db, DoseLog, bottle.due).status == "pending"
    assert [event.type for event in events(db, "intake_not_seen", "pill_removed")] == ["intake_not_seen"]
    assert db.scalar(select(CameraReading.strip_side).where(CameraReading.confidence == 0.92)) == "back"


def test_rule4_pills_from_a_slot_with_no_dose_due(bottle, db, camera):
    baseline(db, bottle.device, {1: 10, 2: 10})
    open_drawer(db, bottle.device)
    photo = take_photo(db, camera, bottle.device, {1: (10, 0.95), 2: (9, 0.95)})

    assert fresh(db, DoseLog, bottle.due).status == "pending"  # the due Glucophage is still open
    assert fresh(db, DoseLog, bottle.later).status == "pending"
    [removed] = events(db, "pill_removed")
    assert (removed.slot_number, removed.matched_dose_id, removed.schedule_id) == (2, None, None)
    note = notes(db)[f"wrong_slot:{photo.id}:2"]
    assert (note.type, note.medicine_name, note.slot_number, note.scheduled_at) == (
        "wrong_slot",
        "Concor",
        2,
        utc(9, 55),  # the dose that is due elsewhere
    )
    assert note.details == {"due_medicine_name": "Glucophage", "due_slot_number": 1}
    assert NotificationOut.model_validate(note).message == (
        "You took Concor from slot 2, but Glucophage in slot 1 is due."
    )
    assert fresh(db, Slot, bottle.slot2).pills_remaining == 9


def test_rule4_does_not_name_a_dose_taken_in_the_same_photo(bottle, db, camera):
    baseline(db, bottle.device, {1: 10, 2: 10})
    open_drawer(db, bottle.device)
    photo = take_photo(db, camera, bottle.device, {1: (9, 0.95), 2: (9, 0.95)})

    assert fresh(db, DoseLog, bottle.due).status in ("taken", "late")  # Glucophage taken in this photo
    note = notes(db)[f"wrong_slot:{photo.id}:2"]
    assert note.details is None
    assert NotificationOut.model_validate(note).message == (
        "You took Concor from slot 2, but it isn't due now. Check which medicine is due."
    )


def test_rule4_names_the_earliest_dose_due_elsewhere(frozen_now, db, user, camera):
    bottle = make_bottle(db, user, concor_at="09:50", slots=3)  # Glucophage 09:55, Concor 09:50
    slot3 = next(slot for slot in bottle.device.slots if slot.slot_number == 3)
    put_in_slot(db, slot3, make_medicine(db, user, name="Aspirin"), pills=10)
    baseline(db, bottle.device, {1: 10, 2: 10, 3: 10})
    open_drawer(db, bottle.device)
    photo = take_photo(db, camera, bottle.device, {1: (10, 0.95), 2: (10, 0.95), 3: (9, 0.95)})

    note = notes(db)[f"wrong_slot:{photo.id}:3"]
    assert (note.medicine_name, note.scheduled_at) == ("Aspirin", utc(9, 50))
    assert note.details == {"due_medicine_name": "Concor", "due_slot_number": 2}
    assert NotificationOut.model_validate(note).message == (
        "You took Aspirin from slot 3, but Concor in slot 2 is due."
    )


def test_rule4_without_any_dose_due(frozen_now, db, user, camera):
    bottle = make_bottle(db, user)
    bottle.due.status = "skipped"
    db.commit()
    baseline(db, bottle.device, {2: 10})
    open_drawer(db, bottle.device)
    photo = take_photo(db, camera, bottle.device, {2: (9, 0.95)})
    note = notes(db)[f"wrong_slot:{photo.id}:2"]
    assert (note.scheduled_at, note.details) == (None, None)
    assert NotificationOut.model_validate(note).message == (
        "You took Concor from slot 2, but it isn't due now. Check which medicine is due."
    )


def test_rule4_low_confidence_removal_is_not_reported(bottle, db, camera):
    baseline(db, bottle.device, {2: 10})
    open_drawer(db, bottle.device)
    take_photo(db, camera, bottle.device, {2: (9, 0.5)})
    assert events(db, "pill_removed") == []
    assert notes(db) == {}


def test_rule5_more_than_a_dose_warns_patient_and_caregivers(bottle, db, camera):
    carer = make_user(db, email="carer@example.com", role=2)
    quiet = make_user(db, email="quiet@example.com", role=2)
    make_link(db, bottle.user, carer)
    make_link(db, bottle.user, quiet, notify_on_missed=False)
    baseline(db, bottle.device, {1: 10})
    open_drawer(db, bottle.device)
    take_photo(db, camera, bottle.device, {1: (8, 0.95)})

    dose = fresh(db, DoseLog, bottle.due)
    assert (dose.status, dose.verified_by, dose.needs_confirmation) == ("taken", "camera", False)
    assert set(notes(db)) == {f"possible_double_dose:{dose.id}", f"possible_double_dose:{dose.id}:{carer.id}"}
    assert notes(db)[f"possible_double_dose:{dose.id}:{carer.id}"].patient_id == bottle.user.id
    assert events(db, "pill_removed")[0].pills_seen == 8
    assert fresh(db, Slot, bottle.slot1).pills_remaining == 8


def test_rule6_refill_changes_only_the_count(bottle, db, camera):
    baseline(db, bottle.device, {1: 2})
    open_drawer(db, bottle.device)
    take_photo(db, camera, bottle.device, {1: (30, 0.95)})

    assert fresh(db, DoseLog, bottle.due).status == "pending"
    assert events(db, "pill_removed", "intake_not_seen", "strip_unreadable") == []
    assert fresh(db, Slot, bottle.slot1).pills_remaining == 30
    assert notes(db) == {}


def test_rule7_unreadable_strip_falls_back_to_the_drawer_rule(bottle, db, camera):
    baseline(db, bottle.device, {1: 10})
    open_drawer(db, bottle.device)
    photo = take_photo(db, camera, bottle.device, {1: (None, 0.3, "back")})

    [unreadable] = events(db, "strip_unreadable")
    assert (unreadable.slot_number, unreadable.pills_seen, unreadable.confidence) == (1, None, 0.3)
    note = notes(db)[f"strip_unreadable:{photo.id}:1"]
    assert (note.medicine_name, note.slot_number) == ("Glucophage", 1)
    dose = fresh(db, DoseLog, bottle.due)
    assert (dose.status, dose.verified_by, dose.needs_confirmation) == ("taken", "device", False)
    assert fresh(db, Slot, bottle.slot1).pills_remaining == 9  # the drawer rule subtracts the dose


@pytest.mark.parametrize("pills_left", [10, 7])  # "nothing taken" / "too much taken", both unsure
def test_rule7_low_confidence_count_is_unreadable(bottle, db, camera, pills_left):
    baseline(db, bottle.device, {1: 10})
    open_drawer(db, bottle.device)
    take_photo(db, camera, bottle.device, {1: (pills_left, 0.5)})
    assert [event.type for event in events(db, "strip_unreadable", "intake_not_seen", "pill_removed")] == [
        "strip_unreadable"
    ]
    assert fresh(db, DoseLog, bottle.due).verified_by == "device"


def test_first_reading_is_a_baseline_and_the_drawer_rule_decides(bottle, db, camera):
    open_drawer(db, bottle.device)
    take_photo(db, camera, bottle.device, {1: (9, 0.95), 2: (10, 0.95)})

    dose = fresh(db, DoseLog, bottle.due)
    assert (dose.status, dose.verified_by) == ("taken", "device")
    assert events(db, "pill_removed", "intake_not_seen", "strip_unreadable") == []
    assert fresh(db, Slot, bottle.slot1).pills_remaining == 9


def test_two_slots_due_at_once_both_seen(frozen_now, db, user, camera):
    bottle = make_bottle(db, user, concor_at="09:50")
    baseline(db, bottle.device, {1: 10, 2: 10})
    open_drawer(db, bottle.device)
    take_photo(db, camera, bottle.device, {1: (9, 0.95), 2: (9, 0.9)})

    for dose in (bottle.due, bottle.later):
        dose = fresh(db, DoseLog, dose)
        assert (dose.status, dose.verified_by, dose.needs_confirmation) == ("taken", "camera", False)
    assert notes(db) == {}


def test_two_unreadable_slots_due_at_once_ask_the_patient(frozen_now, db, user, camera):
    bottle = make_bottle(db, user, concor_at="09:50")
    baseline(db, bottle.device, {1: 10, 2: 10})
    open_drawer(db, bottle.device)
    take_photo(db, camera, bottle.device, {1: (None, 0.2), 2: (None, 0.2)})

    for dose in (bottle.due, bottle.later):
        dose = fresh(db, DoseLog, dose)
        assert (dose.status, dose.verified_by, dose.needs_confirmation) == ("taken", "device", True)
        assert f"dose_unconfirmed:{dose.id}" in notes(db)


def test_readable_count_triggers_low_supply(bottle, db, camera):
    baseline(db, bottle.device, {1: 5, 2: 10})
    open_drawer(db, bottle.device)
    take_photo(db, camera, bottle.device, {1: (4, 0.95), 2: (10, 0.95)})
    assert fresh(db, DoseLog, bottle.due).verified_by == "camera"
    assert [note.type for note in notes(db).values()] == ["low_supply"]
    assert fresh(db, Slot, bottle.slot1).pills_remaining == 4


def test_dose_already_taken_in_the_app_is_not_a_wrong_slot(bottle, db, camera):
    bottle.due.status, bottle.due.source = "taken", "app"
    db.commit()
    baseline(db, bottle.device, {1: 10})
    open_drawer(db, bottle.device)
    take_photo(db, camera, bottle.device, {1: (9, 0.95)})

    [removed] = events(db, "pill_removed")
    assert (removed.matched_dose_id, removed.schedule_id) == (None, bottle.due.schedule_id)
    assert notes(db) == {}
    assert fresh(db, DoseLog, bottle.due).source == "app"


def test_dose_due_at_the_photo_time_without_a_drawer_event(bottle, db, camera):
    baseline(db, bottle.device, {1: 10})
    take_photo(db, camera, bottle.device, {1: (9, 0.95)})  # old firmware / opening not synced yet
    dose = fresh(db, DoseLog, bottle.due)
    assert (dose.verified_by, dose.taken_at) == ("camera", utc(9, 59))


def test_layout_slot_missing_on_the_bottle_is_stored_only(bottle, db, camera):
    baseline(db, bottle.device, {1: 10})
    open_drawer(db, bottle.device)
    photo = take_photo(db, camera, bottle.device, {1: (9, 0.95), 4: (3, 0.95)})
    slots = db.scalars(select(CameraReading.slot_number).where(CameraReading.snapshot_id == photo.id)).all()
    assert sorted(slots) == [1, 4]
    assert [event.slot_number for event in events(db, "pill_removed")] == [1]


# ---------------------------------------------------------------- rule 8 and when the camera can't decide


def test_photo_not_aligned_applies_the_drawer_rule(bottle, db, camera):
    baseline(db, bottle.device, {1: 10})
    open_drawer(db, bottle.device)
    photo = take_photo(db, camera, bottle.device, {}, aligned=False, error="drawer not shut")

    assert fresh(db, DeviceSnapshot, photo).status == "done"
    assert fresh(db, DeviceSnapshot, photo).last_error == "drawer not shut"
    [marker] = events(db, "camera_error")
    assert (marker.slot_number, marker.occurred_at) == (None, utc(9, 58))  # at the opening
    dose = fresh(db, DoseLog, bottle.due)
    assert (dose.status, dose.verified_by) == ("taken", "device")
    opening = events(db, "drawer_opened")[0]
    assert opening.matched_dose_id == dose.id


def test_not_aligned_without_an_opening_uses_the_photo_time(bottle, db, camera):
    take_photo(db, camera, bottle.device, {}, aligned=False)
    [marker] = events(db, "camera_error")
    assert marker.occurred_at == utc(9, 59)
    assert (
        fresh(db, DeviceSnapshot, db.scalars(select(DeviceSnapshot)).one()).last_error == "photo not aligned"
    )
    assert fresh(db, DoseLog, bottle.due).verified_by == "device"


def test_drawer_rule_runs_once_per_opening(bottle, db, camera):
    open_drawer(db, bottle.device)
    take_photo(db, camera, bottle.device, {}, aligned=False)
    dose = fresh(db, DoseLog, bottle.due)
    dose.status, dose.taken_at, dose.source = "pending", None, None  # e.g. the patient said "not taken"
    db.commit()
    take_photo(db, camera, bottle.device, {}, aligned=False, at=utc(9, 59, 30))
    assert fresh(db, DoseLog, bottle.due).status == "pending"  # the marker exists: no second decision


def test_camera_not_usable_marks_the_photo_failed(bottle, db, camera):
    bottle.user.photo_consent_at = None  # consent withdrawn after the photo was taken
    db.commit()
    photo = take_photo(db, camera, bottle.device, {1: (9, 0.95)})
    snap = fresh(db, DeviceSnapshot, photo)
    assert (snap.status, snap.last_error.startswith("camera not usable")) == ("failed", True)
    assert db.scalars(select(CameraReading).where(CameraReading.snapshot_id == photo.id)).all() == []
    assert fresh(db, DoseLog, bottle.due).verified_by == "device"


def test_camera_mode_off_photo_is_failed_without_events(bottle, db, camera, monkeypatch):
    monkeypatch.setattr(settings, "camera_mode", "off")
    photo = take_photo(db, camera, bottle.device, {1: (9, 0.95)})
    assert fresh(db, DeviceSnapshot, photo).status == "failed"
    assert events(db) == []


def test_data_collection_photo_is_not_read(bottle, db, camera):
    photo = snapshot(db, bottle.device, utc(9, 59), trigger="data_collection")
    camera_service.process_snapshot(db, photo)  # no fake reading registered: it must not be read
    db.commit()
    assert fresh(db, DeviceSnapshot, photo).status == "done"


def test_photo_after_the_drawer_rule_decided_only_updates_counts(bottle, db, camera):
    baseline(db, bottle.device, {1: 10})
    open_drawer(db, bottle.device)
    event_service.record_event(db, bottle.device.id, "camera_error", utc(9, 58))  # the timeout fired
    db.commit()
    take_photo(db, camera, bottle.device, {1: (8, 0.95)})

    assert fresh(db, DoseLog, bottle.due).status == "pending"  # the fallback job decides, not the photo
    assert events(db, "pill_removed")[0].matched_dose_id is None
    assert notes(db) == {}
    assert fresh(db, Slot, bottle.slot1).pills_remaining == 8


def test_out_of_order_photo_changes_nothing(bottle, db, camera):
    baseline(db, bottle.device, {1: 10}, at=utc(7))
    baseline(db, bottle.device, {1: 9}, at=utc(10))  # a later photo was read already
    open_drawer(db, bottle.device)
    take_photo(db, camera, bottle.device, {1: (9, 0.95)})
    assert fresh(db, DoseLog, bottle.due).status == "pending"
    assert fresh(db, Slot, bottle.slot1).pills_remaining == 10
    assert events(db, "pill_removed")[0].matched_dose_id is None


# ---------------------------------------------------------------- modes


def test_shadow_mode_drawer_decides_and_camera_events_are_stored(bottle, db, camera, monkeypatch):
    monkeypatch.setattr(settings, "camera_mode", "shadow")
    baseline(db, bottle.device, {1: 10, 2: 10})
    result = open_drawer(db, bottle.device)
    assert result.matched_dose_ids == [bottle.due.id]  # the drawer rule, right away
    take_photo(db, camera, bottle.device, {1: (8, 0.95), 2: (9, 0.95)})

    dose = fresh(db, DoseLog, bottle.due)
    assert (dose.status, dose.verified_by, dose.needs_confirmation) == ("taken", "device", False)
    removed = events(db, "pill_removed")
    assert [(event.slot_number, event.matched_dose_id) for event in removed] == [(1, None), (2, None)]
    assert removed[0].schedule_id == bottle.due.schedule_id  # what the camera would have matched
    assert notes(db) == {}  # no double-dose / wrong-slot alerts from an unvalidated camera
    assert fresh(db, Slot, bottle.slot1).pills_remaining == 9  # the drawer rule's count, not the camera's
    assert fresh(db, Slot, bottle.slot2).pills_remaining == 10


def test_shadow_mode_unreadable_and_not_aligned_are_stored(bottle, db, camera, monkeypatch):
    monkeypatch.setattr(settings, "camera_mode", "shadow")
    baseline(db, bottle.device, {1: 10})
    open_drawer(db, bottle.device)
    take_photo(db, camera, bottle.device, {1: (None, 0.1)})
    take_photo(db, camera, bottle.device, {}, aligned=False, at=utc(9, 59, 30))
    assert [event.type for event in events(db, "strip_unreadable", "camera_error")] == [
        "camera_error",  # at the opening (09:58)
        "strip_unreadable",
    ]
    assert notes(db) == {}
    assert fresh(db, DoseLog, bottle.due).verified_by == "device"


def test_mode_off_drawer_rule_applies_immediately(bottle, db, monkeypatch):
    monkeypatch.setattr(settings, "camera_mode", "off")
    result = open_drawer(db, bottle.device)
    assert result.matched_dose_ids == [bottle.due.id]
    dose = fresh(db, DoseLog, bottle.due)
    assert (dose.status, dose.source, dose.verified_by, dose.taken_at) == (
        "taken",
        "device",
        "device",
        utc(9, 58),
    )
    assert events(db, "drawer_opened")[0].matched_dose_id == dose.id
    [marker] = events(db, "camera_error")  # decided: drawer_fallback never decides it again
    assert (marker.slot_number, marker.occurred_at) == (None, utc(9, 58))


@pytest.mark.parametrize("old_mode", ["off", "shadow"])
def test_switching_camera_mode_on_does_not_decide_old_openings_again(
    bottle, db, camera, monkeypatch, old_mode
):
    from app.services import dose_service

    monkeypatch.setattr(settings, "camera_mode", old_mode)
    assert open_drawer(db, bottle.device, at=utc(9, 55)).matched_dose_ids == [bottle.due.id]
    dose = fresh(db, DoseLog, bottle.due)
    dose.needs_confirmation = True  # e.g. the app asked "Did you take it?"
    dose_service.confirm_dose(db, dose, taken=False)  # the patient: "not taken"
    db.commit()
    assert fresh(db, DoseLog, bottle.due).status == "pending"

    monkeypatch.setattr(settings, "camera_mode", "on")
    assert camera_service.apply_drawer_fallback(db) == 0
    assert fresh(db, DoseLog, bottle.due).status == "pending"


def test_unpaired_bottle_openings_are_never_decided_after_pairing(frozen_now, db, user, camera):
    device = make_device(db, serial="MC-CAM-LATE", slots=1)
    open_drawer(db, device, at=utc(9, 55))
    device.owner_id = user.id
    db.commit()
    assert camera_service.apply_drawer_fallback(db) == 0
    [marker] = events(db, "camera_error")
    assert (marker.device_id, marker.occurred_at) == (device.id, utc(9, 55))


def test_drawer_rule_with_two_doses_due_asks_about_each(frozen_now, db, user, monkeypatch):
    monkeypatch.setattr(settings, "camera_mode", "off")
    bottle = make_bottle(db, user, concor_at="09:50")
    result = open_drawer(db, bottle.device)
    assert result.matched_dose_ids == [bottle.due.id, bottle.later.id]
    for dose in (bottle.due, bottle.later):
        dose = fresh(db, DoseLog, dose)
        assert (dose.status, dose.verified_by, dose.needs_confirmation) == ("taken", "device", True)
        assert f"dose_unconfirmed:{dose.id}" in notes(db)
    assert events(db, "drawer_opened")[0].matched_dose_id is None  # ambiguous


def test_drawer_rule_with_nothing_due(bottle, db, monkeypatch):
    monkeypatch.setattr(settings, "camera_mode", "off")
    assert open_drawer(db, bottle.device, at=utc(6)).matched_dose_ids == []


def test_drawer_rule_skips_a_dose_recorded_concurrently(bottle, db, monkeypatch):
    from app.exceptions import Conflict
    from app.services import dose_service

    monkeypatch.setattr(settings, "camera_mode", "off")

    def race(*args, **kwargs):
        raise Conflict("race", code="DOSE_ALREADY_RECORDED")

    monkeypatch.setattr(dose_service, "mark_taken", race)
    assert open_drawer(db, bottle.device).matched_dose_ids == []


def test_camera_take_skips_a_dose_recorded_concurrently(bottle, db, camera, monkeypatch):
    from app.exceptions import Conflict
    from app.services import dose_service

    def race(*args, **kwargs):
        raise Conflict("race", code="DOSE_ALREADY_RECORDED")

    baseline(db, bottle.device, {1: 10})
    open_drawer(db, bottle.device)
    monkeypatch.setattr(dose_service, "mark_taken", race)
    take_photo(db, camera, bottle.device, {1: (8, 0.95)})
    assert events(db, "pill_removed")[0].matched_dose_id is None
    assert notes(db) == {}


def test_on_mode_without_photo_consent_uses_the_drawer_rule_at_once(bottle, db, camera):
    bottle.user.photo_consent_at = None
    db.commit()
    assert open_drawer(db, bottle.device).matched_dose_ids == [bottle.due.id]
    [marker] = events(db, "camera_error")
    assert marker.occurred_at == utc(9, 58)  # tells drawer_fallback this opening is decided


def test_unpaired_bottle_drawer_events_are_only_stored(frozen_now, db, monkeypatch):
    monkeypatch.setattr(settings, "camera_mode", "off")
    device = make_device(db, serial="MC-CAM-FREE")
    result = open_drawer(db, device)
    assert (result.saved, result.matched_dose_ids) == (1, [])
    slot_closed = DeviceEventIn(type="slot_closed", occurred_at=utc(9, 59), slot_number=1)
    assert event_service.ingest_events(db, device, [slot_closed]).saved == 1
    assert sorted(event.type for event in events(db)) == ["camera_error", "drawer_opened", "slot_closed"]


def test_camera_usable_needs_mode_camera_and_consent(bottle, db, monkeypatch):
    monkeypatch.setattr(settings, "camera_mode", "shadow")
    assert event_service.camera_usable(bottle.device) is True
    assert event_service.camera_decides(bottle.device) is False
    bottle.device.camera_enabled = False
    assert event_service.camera_usable(bottle.device) is False
    bottle.device.camera_enabled = True
    monkeypatch.setattr(settings, "camera_mode", "off")
    assert event_service.camera_usable(bottle.device) is False


def test_an_implausible_drop_is_treated_as_unreadable_not_as_taken(bottle, db, camera):
    """A confident count that says 6 pills vanished at once (dose 1) is far likelier a miscount by the model
    than a real overdose: no double-dose alarm, the drawer rule decides and the patient is asked."""
    baseline(db, bottle.device, {1: 10})
    open_drawer(db, bottle.device)
    photo = take_photo(db, camera, bottle.device, {1: (4, 0.95)})

    assert [event.type for event in events(db, "strip_unreadable", "pill_removed")] == ["strip_unreadable"]
    assert f"strip_unreadable:{photo.id}:1" in notes(db)
    assert not any(key.startswith("possible_double_dose") for key in notes(db))
    assert fresh(db, DoseLog, bottle.due).verified_by == "device"


# ---------------------------------------------------------------- new-strip reminder (shadow and on)


@pytest.fixture
def shadow(camera, monkeypatch) -> Camera:
    """The fake camera with CAMERA_MODE=shadow, the mode the bottle runs in."""
    monkeypatch.setattr(settings, "camera_mode", "shadow")
    return camera


def strip_key(slot: Slot, day: str = "2026-11-26") -> str:
    return f"low_supply:strip:{slot.id}:{day}"


def see_slot1(db: Session, camera: Camera, bottle: Bottle, *counts: int) -> None:
    """One photo per count of slot 1, a minute apart and all before now."""
    for minute, pills in enumerate(counts, start=30):
        take_photo(db, camera, bottle.device, {1: (pills, 0.95)}, at=utc(9, minute))


@pytest.mark.parametrize(
    ("before", "now", "side", "reason", "message"),
    [
        (
            1,
            0,
            "front",
            "strip_empty",
            "Slot 1 looks empty. Please check it and add a new strip of Glucophage.",
        ),
        (
            1,
            0,
            "none",  # no strip in the slot at all
            "strip_empty",
            "Slot 1 looks empty. Please check it and add a new strip of Glucophage.",
        ),
        (
            2,
            1,
            "front",
            "strip_last_pill",
            "Slot 1 looks like it has only one pill left. "
            "Please check it and add a new strip of Glucophage soon.",
        ),
    ],
)
def test_shadow_mode_reminds_to_add_a_strip_and_changes_nothing_else(
    bottle, db, shadow, before, now, side, reason, message
):
    make_link(db, bottle.user, make_user(db, email="carer@example.com", role=2))
    baseline(db, bottle.device, {1: before, 2: 10})
    take_photo(db, shadow, bottle.device, {1: (now, 0.95, side), 2: (10, 0.95)})

    [note] = notes(db).values()  # the patient only, not the caregiver
    assert (note.id, note.type, note.user_id) == (strip_key(bottle.slot1), "low_supply", bottle.user.id)
    assert (note.medicine_name, note.slot_number, note.patient_id) == ("Glucophage", 1, None)
    assert note.details == {"reason": reason, "pills_seen": now}
    assert NotificationOut.model_validate(note).message == message
    dose = fresh(db, DoseLog, bottle.due)
    assert (dose.status, dose.verified_by) == ("pending", None)
    assert fresh(db, Slot, bottle.slot1).pills_remaining == 10


def test_on_mode_sends_only_the_strip_reminder_for_one_photo(bottle, db, camera):
    baseline(db, bottle.device, {1: 2})
    open_drawer(db, bottle.device)
    take_photo(db, camera, bottle.device, {1: (1, 0.95)})
    assert fresh(db, DoseLog, bottle.due).verified_by == "camera"
    assert fresh(db, Slot, bottle.slot1).pills_remaining == 1  # low, but the strip reminder says it already
    assert set(notes(db)) == {strip_key(bottle.slot1)}


def test_no_strip_reminder_with_the_camera_off(bottle, db, shadow, monkeypatch):
    monkeypatch.setattr(settings, "camera_mode", "off")
    baseline(db, bottle.device, {1: 1})
    see_slot1(db, shadow, bottle, 0)
    assert notes(db) == {}


@pytest.mark.parametrize("mode", ["shadow", "on"])
def test_no_strip_reminder_when_the_setting_is_off(bottle, db, camera, monkeypatch, mode):
    monkeypatch.setattr(settings, "camera_mode", mode)
    monkeypatch.setattr(settings, "camera_strip_reminder", False)
    baseline(db, bottle.device, {1: 2})
    see_slot1(db, camera, bottle, 1)
    assert strip_key(bottle.slot1) not in notes(db)
    assert len(notes(db)) == (1 if mode == "on" else 0)  # on: the count-based alert is back


def test_strip_reminder_is_on_by_default():
    assert type(settings).model_fields["camera_strip_reminder"].default is True


@pytest.mark.parametrize(
    "reading",
    [
        (0, 0.79),  # not sure enough
        (0, 0.3, "none"),  # no pockets found, but something lies in the slot
        (1, 0.5, "back"),  # foil up: the confidence is capped
        (None, 0.0, "none"),  # not readable at all
        (2, 0.95),  # two pills are not "nearly empty"
    ],
)
def test_no_strip_reminder_without_a_clear_nearly_empty_reading(bottle, db, shadow, reading):
    baseline(db, bottle.device, {1: 2})
    take_photo(db, shadow, bottle.device, {1: reading})
    assert notes(db) == {}


def test_no_strip_reminder_for_test_photos_or_photos_not_aligned(bottle, db, shadow):
    baseline(db, bottle.device, {1: 1})
    photo = snapshot(db, bottle.device, utc(9, 58), trigger="data_collection")  # the camera test's too
    shadow.sees(photo.storage_key, {1: (0, 0.95)})
    camera_service.process_snapshot(db, photo)
    take_photo(db, shadow, bottle.device, {1: (0, 0.95)}, aligned=False)
    assert notes(db) == {}


@pytest.mark.parametrize("before", [None, 8])  # a first reading / a jump no patient makes
def test_a_surprising_empty_strip_waits_for_the_next_photo(bottle, db, shadow, before):
    if before is not None:
        baseline(db, bottle.device, {1: before})
    see_slot1(db, shadow, bottle, 0)
    assert notes(db) == {}
    take_photo(db, shadow, bottle.device, {1: (0, 0.95)})
    assert set(notes(db)) == {strip_key(bottle.slot1)}


def test_a_miscount_that_the_next_photo_does_not_repeat_sends_nothing(bottle, db, shadow):
    baseline(db, bottle.device, {1: 8})
    see_slot1(db, shadow, bottle, 0, 8, 7)
    assert notes(db) == {}


@pytest.mark.parametrize("unsure", [(0, 0.3, "none"), (1, 0.5, "back"), (0, 0.5, "back"), (2, 0.5, "back")])
def test_an_unsure_photo_cannot_agree_with_a_nearly_empty_one(bottle, db, shadow, unsure):
    """8 pills, then a foil-up or cluttered photo, then one miscount of 1: still only one clear photo."""
    baseline(db, bottle.device, {1: 8})
    take_photo(db, shadow, bottle.device, {1: unsure}, at=utc(9, 30))
    take_photo(db, shadow, bottle.device, {1: (1, 0.85)}, at=utc(9, 40))
    assert notes(db) == {}
    take_photo(db, shadow, bottle.device, {1: (1, 0.85)})  # the second clear photo agrees
    assert set(notes(db)) == {strip_key(bottle.slot1)}


def test_an_unsure_photo_does_not_hide_the_clear_one_before_it(bottle, db, shadow):
    baseline(db, bottle.device, {1: 2})
    take_photo(db, shadow, bottle.device, {1: (8, 0.5, "back")}, at=utc(9, 30))
    take_photo(db, shadow, bottle.device, {1: (1, 0.95)})
    assert set(notes(db)) == {strip_key(bottle.slot1)}


@pytest.mark.parametrize(("before", "reminded"), [(4, True), (5, False)])
def test_strip_reminder_guard_counts_pills_per_dose(frozen_now, db, user, shadow, before, reminded):
    bottle = make_bottle(db, user, per_dose=2)  # at most 2 doses at once: 4 pills
    baseline(db, bottle.device, {1: before})
    see_slot1(db, shadow, bottle, 0)
    assert (strip_key(bottle.slot1) in notes(db)) is reminded


def test_strip_counts_from_before_the_slots_were_marked_again_do_not_agree(bottle, db, shadow):
    baseline(db, bottle.device, {1: 1})
    bottle.device.slot_positions = {"edges": [], "guards": {}, "set_at": "2100-01-01T00:00:00+00:00"}
    db.commit()
    see_slot1(db, shadow, bottle, 0)
    assert notes(db) == {}


@pytest.mark.parametrize("mode", ["shadow", "on"])
def test_no_strip_reminder_from_a_superseded_photo(bottle, db, camera, monkeypatch, mode):
    monkeypatch.setattr(settings, "camera_mode", mode)
    baseline(db, bottle.device, {1: 1}, at=utc(7))
    baseline(db, bottle.device, {1: 10}, at=utc(10))  # the new strip was already seen
    see_slot1(db, camera, bottle, 0)
    assert notes(db) == {}


@pytest.mark.parametrize(
    ("change", "reminded"),
    [
        ({"is_active": False}, False),
        ({"end_date": date(2026, 11, 25)}, False),
        ({"end_date": date(2026, 11, 26)}, True),  # the last day still counts
    ],
)
def test_strip_reminder_needs_a_running_schedule(bottle, db, shadow, change, reminded):
    for name, value in change.items():
        setattr(bottle.due.schedule, name, value)
    db.commit()
    baseline(db, bottle.device, {1: 1})
    see_slot1(db, shadow, bottle, 0)
    assert (strip_key(bottle.slot1) in notes(db)) is reminded


def test_a_schedule_of_another_medicine_in_the_slot_does_not_count(bottle, db, shadow):
    put_in_slot(db, bottle.slot1, make_medicine(db, bottle.user, name="Aspirin"), pills=10)
    baseline(db, bottle.device, {1: 1})
    see_slot1(db, shadow, bottle, 0)
    assert notes(db) == {}


def test_no_strip_reminder_without_a_medicine_or_an_owner(bottle, db, shadow, monkeypatch):
    baseline(db, bottle.device, {1: 1, 2: 1})
    bottle.slot1.medicine_id = None
    db.commit()
    see_slot1(db, shadow, bottle, 0)
    monkeypatch.setattr(event_service, "camera_usable", lambda device: True)  # it needs an owner's consent
    bottle.device.owner_id = None
    db.commit()
    take_photo(db, shadow, bottle.device, {2: (0, 0.95)})
    assert notes(db) == {}


def test_strip_reminder_once_a_day_until_a_new_strip_is_seen(bottle, db, shadow):
    baseline(db, bottle.device, {1: 2})
    see_slot1(db, shadow, bottle, 1, 0, 0)
    first = strip_key(bottle.slot1)
    assert set(notes(db)) == {first}
    assert notes(db)[first].details == {"reason": "strip_last_pill", "pills_seen": 1}

    with time_machine.travel(FROZEN_NOW + timedelta(days=1), tick=False):
        take_photo(db, shadow, bottle.device, {1: (0, 0.95)}, at=utc(9, 40) + timedelta(days=1))
    assert set(notes(db)) == {first, strip_key(bottle.slot1, "2026-11-27")}

    with time_machine.travel(FROZEN_NOW + timedelta(days=2), tick=False):
        for minute, pills in enumerate((10, 9)):
            at = utc(9, minute) + timedelta(days=2)
            take_photo(db, shadow, bottle.device, {1: (pills, 0.95)}, at=at)
    assert len(notes(db)) == 2


def test_strip_reminder_day_is_the_owners_local_day(bottle, db, shadow):
    bottle.user.timezone = "Africa/Cairo"
    db.commit()
    baseline(db, bottle.device, {1: 1})
    with time_machine.travel(utc(22, 30), tick=False):  # 00:30 on the 27th in Cairo
        take_photo(db, shadow, bottle.device, {1: (0, 0.95)}, at=utc(22, 29))
    assert set(notes(db)) == {strip_key(bottle.slot1, "2026-11-27")}


def test_reading_a_photo_again_does_not_repeat_the_strip_reminder(bottle, db, shadow, monkeypatch):
    baseline(db, bottle.device, {1: 1})
    photo = snapshot(db, bottle.device, utc(9, 59), status="queued")
    shadow.sees(photo.storage_key, {1: (0, 0.95)})
    finish = camera_service._finish

    def crash(snapshot, status="done"):
        raise RuntimeError("lost the database right after the readings")

    monkeypatch.setattr(camera_service, "_finish", crash)
    camera_service.classify_queued(db)
    db.commit()
    assert notes(db) == {}  # the failed read left nothing behind

    monkeypatch.setattr(camera_service, "_finish", finish)
    camera_service.classify_queued(db)
    db.commit()
    assert set(notes(db)) == {strip_key(bottle.slot1)}

    db.execute(delete(CameraReading).where(CameraReading.snapshot_id == photo.id))
    camera_service.process_snapshot(db, photo)
    db.commit()
    assert set(notes(db)) == {strip_key(bottle.slot1)}
