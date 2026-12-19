from datetime import UTC, datetime

from app.models import Device, DoseLog, ScheduleEvent, Slot, UserSettings
from app.services import dose_service
from tests.conftest import make_user
from tests.factories import (
    DEVICE_SECRET,
    PAIRING_CODE,
    make_device,
    make_dose_log,
    make_medicine,
    make_schedule,
    put_in_slot,
)

API = "/api/v1/device-api"
DEV = {"X-Device-Serial": "MC-TEST-0001", "X-Device-Secret": DEVICE_SECRET}


def utc(day: int, hour: int, minute: int = 0, second: int = 0) -> datetime:
    return datetime(2026, 11, day, hour, minute, second, tzinfo=UTC)


def iso(moment: datetime) -> str:
    return moment.isoformat().replace("+00:00", "Z")


def bottle_with_dose(db, user, scheduled=None, pills=10, per_dose=1):
    device = make_device(db, owner=user)
    medicine = make_medicine(db, user, pills=per_dose)
    slot = put_in_slot(db, device.slots[0], medicine, pills=pills)
    schedule = make_schedule(db, medicine, slot, times=["08:00", "20:00"])
    dose = make_dose_log(db, schedule, scheduled or utc(26, 8))
    return device, slot, schedule, dose


def opened(slot_number, at, kind="slot_opened"):
    return {"slot_number": slot_number, "type": kind, "occurred_at": iso(at)}


# --- authentication -------------------------------------------------------------------


def test_device_auth(frozen_now, client, db):
    make_device(db)
    assert client.get(f"{API}/schedule").json()["code"] == "DEVICE_AUTH_FAILED"
    wrong = {**DEV, "X-Device-Secret": "nope"}
    assert client.get(f"{API}/schedule", headers=wrong).status_code == 401
    unknown = {**DEV, "X-Device-Serial": "MC-NOPE"}
    assert client.get(f"{API}/schedule", headers=unknown).status_code == 401
    lower = {**DEV, "X-Device-Serial": "mc-test-0001"}
    assert client.get(f"{API}/schedule", headers=lower).status_code == 200


def test_heartbeat_marks_online_and_firmware(frozen_now, client, db, user, auth_headers):
    device = make_device(db, owner=user)
    assert client.post(f"{API}/heartbeat", headers=DEV, json={"firmware_version": "1.0.3"}).status_code == 204
    out = client.get(f"/api/v1/devices/{device.id}", headers=auth_headers).json()
    assert (out["firmware_version"], out["is_online"]) == ("1.0.3", True)
    assert (
        client.post(f"{API}/heartbeat", headers=DEV, json={"firmware_version": "bad version!"}).status_code
        == 422
    )


# --- schedule download ----------------------------------------------------------------


def test_schedule_for_unpaired_bottle_has_defaults_and_no_doses(frozen_now, client, db):
    make_device(db)
    body = client.get(f"{API}/schedule", headers=DEV).json()
    assert body["doses"] == []
    assert body["settings"] == {
        "buzzer": True,
        "led_color": "blue",
        "snooze_min": 10,
        "max_snoozes": 3,
        "quiet_hours_start": None,
        "quiet_hours_end": None,
    }
    assert body["server_time"].startswith("2026-11-26T10:00:00")


def test_schedule_lists_pending_doses_for_next_24h(frozen_now, client, db, user):
    settings = db.get(UserSettings, user.id)
    settings.led_color, settings.snooze_min, settings.buzzer = "green", 5, False
    db.commit()
    device, slot, schedule, _ = bottle_with_dose(db, user, scheduled=utc(26, 9, 30), per_dose=2)
    upcoming = make_dose_log(db, schedule, utc(26, 20))
    make_dose_log(db, schedule, utc(27, 8))
    make_dose_log(db, schedule, utc(27, 20))  # beyond 24 h
    make_dose_log(db, schedule, utc(26, 7), status="taken")
    make_dose_log(db, schedule, utc(26, 6, 30))  # pending but its window ended at 07:30
    other = make_device(db, owner=make_user(db, email="o@example.com"), serial="MC-OTHER")
    assert other.id != device.id

    body = client.get(f"{API}/schedule", headers=DEV).json()
    assert (body["settings"]["led_color"], body["settings"]["snooze_min"], body["settings"]["buzzer"]) == (
        "green",
        5,
        False,
    )
    assert [d["scheduled_at"][:16] for d in body["doses"]] == [
        "2026-11-26T09:30",
        "2026-11-26T20:00",
        "2026-11-27T08:00",
    ]
    first = body["doses"][0]
    assert (first["slot_number"], first["pills"]) == (1, 2)
    assert first["window_end"].startswith("2026-11-26T10:30")  # missed_after_min 60
    assert body["doses"][1]["dose_id"] == str(upcoming.id)


# --- events ---------------------------------------------------------------------------


def test_slot_opened_marks_dose_taken_and_lowers_pills(frozen_now, client, db, user):
    _, slot, _, dose = bottle_with_dose(db, user, pills=10, per_dose=2)
    events = [opened(1, utc(26, 8, 2)), opened(1, utc(26, 8, 2, 15), "slot_closed")]
    response = client.post(f"{API}/events", headers=DEV, json={"events": events})
    assert response.status_code == 200, response.text
    assert response.json() == {
        "saved": 2,
        "duplicates": 0,
        "rejected": [],
        "matched_dose_ids": [str(dose.id)],
    }

    db.expire_all()
    fresh = db.get(DoseLog, dose.id)
    assert (fresh.status, fresh.source) == ("taken", "device")
    assert fresh.taken_at == utc(26, 8, 2)
    assert db.get(Slot, slot.id).pills_remaining == 8
    event = db.query(ScheduleEvent).filter_by(type="slot_opened").one()
    assert (event.matched_dose_id, event.schedule_id) == (dose.id, dose.schedule_id)


def test_resending_is_safe(frozen_now, client, db, user):
    _, slot, _, dose = bottle_with_dose(db, user)
    batch = {
        "events": [
            opened(1, utc(26, 8, 5)),
            {"slot_number": None, "type": "sensor_error", "occurred_at": iso(utc(26, 9))},
        ]
    }
    client.post(f"{API}/events", headers=DEV, json=batch)
    again = client.post(f"{API}/events", headers=DEV, json=batch).json()
    assert again == {"saved": 0, "duplicates": 2, "rejected": [], "matched_dose_ids": []}
    db.expire_all()
    assert db.get(Slot, slot.id).pills_remaining == 9  # decremented once


def test_late_and_out_of_order(frozen_now, client, db, user):
    _, _, _, dose = bottle_with_dose(db, user)
    # Offline batch sent in reverse order: closed first, then the opening 40 min late.
    events = [opened(1, utc(26, 8, 41), "slot_closed"), opened(1, utc(26, 8, 40))]
    result = client.post(f"{API}/events", headers=DEV, json={"events": events}).json()
    assert result["matched_dose_ids"] == [str(dose.id)]
    db.expire_all()
    assert db.get(DoseLog, dose.id).status == "late"


def test_missed_dose_is_corrected_by_a_late_synced_opening(frozen_now, client, db, user):
    _, _, _, dose = bottle_with_dose(db, user, scheduled=utc(26, 6))
    dose.status, dose.source = "missed", "auto"  # the sweeper closed it at 07:00
    db.commit()
    # The bottle was offline; its 06:10 opening arrives now.
    result = client.post(f"{API}/events", headers=DEV, json={"events": [opened(1, utc(26, 6, 10))]}).json()
    assert result["matched_dose_ids"] == [str(dose.id)]
    db.expire_all()
    assert (db.get(DoseLog, dose.id).status, db.get(DoseLog, dose.id).source) == ("taken", "device")


def test_rejected_and_unmatched_events(frozen_now, client, db, user):
    bottle_with_dose(db, user)
    events = [
        opened(1, utc(26, 10, 6)),  # 6 min in the future
        opened(1, utc(18, 9)),  # older than 7 days
        opened(9, utc(26, 8)),  # no slot 9
        opened(2, utc(26, 8, 1)),  # empty slot: stored, nothing to match
        opened(1, utc(26, 3)),  # outside every window: stored, no match
    ]
    result = client.post(f"{API}/events", headers=DEV, json={"events": events}).json()
    assert result["saved"] == 2
    assert [r["index"] for r in result["rejected"]] == [0, 1, 2]
    assert "future" in result["rejected"][0]["reason"]
    assert result["matched_dose_ids"] == []


def test_unpaired_bottle_events_are_stored_not_matched(frozen_now, client, db):
    make_device(db)
    result = client.post(f"{API}/events", headers=DEV, json={"events": [opened(1, utc(26, 9))]}).json()
    assert (result["saved"], result["matched_dose_ids"]) == (1, [])


def test_dose_conflict_during_matching_is_ignored(frozen_now, client, db, user, monkeypatch):
    bottle_with_dose(db, user)

    def boom(*args, **kwargs):
        from app.exceptions import Conflict

        raise Conflict("race", code="DOSE_ALREADY_RECORDED")

    monkeypatch.setattr(dose_service, "mark_taken", boom)
    result = client.post(f"{API}/events", headers=DEV, json={"events": [opened(1, utc(26, 8, 1))]}).json()
    assert (result["saved"], result["matched_dose_ids"]) == (1, [])


def test_events_validation(frozen_now, client, db):
    make_device(db)
    assert client.post(f"{API}/events", headers=DEV, json={"events": []}).status_code == 422
    too_many = [opened(1, utc(26, 9, 0, s % 60)) for s in range(101)]
    assert client.post(f"{API}/events", headers=DEV, json={"events": too_many}).status_code == 422
    naive = {"events": [{"slot_number": 1, "type": "slot_opened", "occurred_at": "2026-11-26T09:00:00"}]}
    assert client.post(f"{API}/events", headers=DEV, json=naive).status_code == 422
    bad_type = {"events": [{"slot_number": 1, "type": "exploded", "occurred_at": iso(utc(26, 9))}]}
    assert client.post(f"{API}/events", headers=DEV, json=bad_type).status_code == 422


# --- pairing codes and lockout --------------------------------------------------------


def pair(client, headers, code):
    body = {"serial_number": "MC-TEST-0001", "pairing_code": code}
    return client.post("/api/v1/devices/pair", headers=headers, json=body)


def test_wrong_codes_cancel_the_code_after_five_tries(frozen_now, client, db, auth_headers):
    device = make_device(db)
    for attempt in range(1, 5):
        assert pair(client, auth_headers, "000000").json()["code"] == "PAIRING_FAILED"
        db.expire_all()
        assert db.get(Device, device.id).pairing_failed_attempts == attempt
    pair(client, auth_headers, "000000")  # 5th miss cancels the code
    db.expire_all()
    assert db.get(Device, device.id).pairing_code_hash is None
    assert pair(client, auth_headers, PAIRING_CODE).json()["code"] == "PAIRING_FAILED"

    # The bottle shows a fresh code; pairing works and the counter is clear.
    assert client.post(f"{API}/pairing-code", headers=DEV, json={"pairing_code": "135790"}).status_code == 204
    assert pair(client, auth_headers, "135790").status_code == 200
    db.expire_all()
    assert db.get(Device, device.id).pairing_failed_attempts == 0


def test_paired_bottle_cannot_set_a_new_code(frozen_now, client, db, user):
    make_device(db, owner=user)
    response = client.post(f"{API}/pairing-code", headers=DEV, json={"pairing_code": "135790"})
    assert (response.status_code, response.json()["code"]) == (409, "DEVICE_ALREADY_PAIRED")
    assert client.post(f"{API}/pairing-code", headers=DEV, json={"pairing_code": "12ab56"}).status_code == 422


def test_schedule_stops_offering_a_dose_at_its_window_end(frozen_now, client, db, user):
    _, _, _, dose = bottle_with_dose(db, user, scheduled=utc(26, 9))  # window ends 10:00 == now
    body = client.get(f"{API}/schedule", headers=DEV).json()
    assert str(dose.id) not in [d["dose_id"] for d in body["doses"]]


# --- security regressions -------------------------------------------------------------


def test_previous_owners_doses_are_never_matched_or_sent(frozen_now, client, db, user):
    """After a bottle changes hands, the old patient's open doses on that slot stay theirs."""
    old_owner = make_user(db, email="old.owner@example.com")
    device = make_device(db, owner=user)
    old_medicine = make_medicine(db, old_owner, name="Old patient's pill")
    old_schedule = make_schedule(db, old_medicine, device.slots[0])  # left behind on slot 1
    old_dose = make_dose_log(db, old_schedule, utc(26, 9, 45))
    new_medicine = make_medicine(db, user, name="New patient's pill")
    put_in_slot(db, device.slots[0], new_medicine)

    body = client.get(f"{API}/schedule", headers=DEV).json()
    assert body["doses"] == []
    result = client.post(f"{API}/events", headers=DEV, json={"events": [opened(1, utc(26, 9, 50))]}).json()
    assert result["matched_dose_ids"] == []
    db.expire_all()
    assert db.get(DoseLog, old_dose.id).status == "pending"


def test_unpaired_bottle_is_told_when_it_needs_a_new_code(frozen_now, client, db):
    device = make_device(db)
    assert client.get(f"{API}/schedule", headers=DEV).json()["pairing_code_needed"] is False
    device.pairing_code_hash = None  # e.g. cancelled after 5 wrong tries
    db.commit()
    assert client.get(f"{API}/schedule", headers=DEV).json()["pairing_code_needed"] is True


def test_bottle_opening_that_reaches_the_threshold_alerts_low_supply(
    frozen_now, client, db, user, auth_headers
):
    _, slot, _, _ = bottle_with_dose(db, user, pills=6, per_dose=1)  # default threshold 5
    client.post(f"{API}/events", headers=DEV, json={"events": [opened(1, utc(26, 8, 3))]})
    feed = client.get("/api/v1/notifications", headers=auth_headers).json()
    assert [(n["type"], n["slot_number"]) for n in feed] == [("low_supply", 1)]
    assert feed[0]["id"] == f"low_supply:{slot.id}:2026-11-26"


# --- drawer bottle (one drawer, camera on top) ----------------------------------------


def drawer(kind, at):
    return {"slot_number": None, "type": kind, "occurred_at": iso(at)}


def test_drawer_and_slot_events_validate_slot_number(frozen_now, client, db):
    make_device(db)
    for event in (
        {"slot_number": 1, "type": "drawer_opened", "occurred_at": iso(utc(26, 9))},
        {"slot_number": 2, "type": "drawer_closed", "occurred_at": iso(utc(26, 9))},
        {"slot_number": None, "type": "slot_opened", "occurred_at": iso(utc(26, 9))},
        {"type": "slot_closed", "occurred_at": iso(utc(26, 9))},
    ):
        response = client.post(f"{API}/events", headers=DEV, json={"events": [event]})
        assert (response.status_code, response.json()["code"]) == (422, "VALIDATION_ERROR"), event


def test_drawer_opened_takes_the_due_dose_when_the_camera_is_off(frozen_now, client, db, user, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "camera_mode", "off")
    _, slot, _, dose = bottle_with_dose(db, user, pills=10)
    events = [drawer("drawer_opened", utc(26, 8, 2)), drawer("drawer_closed", utc(26, 8, 2, 20))]
    result = client.post(f"{API}/events", headers=DEV, json={"events": events}).json()
    assert result == {"saved": 2, "duplicates": 0, "rejected": [], "matched_dose_ids": [str(dose.id)]}

    db.expire_all()
    fresh = db.get(DoseLog, dose.id)
    assert (fresh.status, fresh.source, fresh.verified_by, fresh.needs_confirmation) == (
        "taken",
        "device",
        "device",
        False,
    )
    assert db.get(Slot, slot.id).pills_remaining == 9
    again = client.post(f"{API}/events", headers=DEV, json={"events": events}).json()
    assert (again["duplicates"], again["matched_dose_ids"]) == (2, [])


def test_drawer_opened_waits_for_the_camera_when_it_decides(frozen_now, client, db, user, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "camera_mode", "on")
    user.photo_consent_at = frozen_now
    db.commit()
    _, _, _, dose = bottle_with_dose(db, user)
    result = client.post(
        f"{API}/events", headers=DEV, json={"events": [drawer("drawer_opened", utc(26, 8, 2))]}
    )
    assert result.json()["matched_dose_ids"] == []
    db.expire_all()
    assert db.get(DoseLog, dose.id).status == "pending"


def test_slot_opened_still_works_with_the_camera_on(frozen_now, client, db, user, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "camera_mode", "on")
    _, _, _, dose = bottle_with_dose(db, user)
    result = client.post(f"{API}/events", headers=DEV, json={"events": [opened(1, utc(26, 8, 2))]}).json()
    assert result["matched_dose_ids"] == [str(dose.id)]
    db.expire_all()
    assert db.get(DoseLog, dose.id).verified_by == "device"
