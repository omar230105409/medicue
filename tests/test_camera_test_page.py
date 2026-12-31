"""GET /devices/{id}/camera-test: the newest photo with the slot and pill outlines."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select

from app.config import settings
from app.core.security import hash_token
from app.core.timeutil import utcnow
from app.models import CameraReading, ScheduleEvent
from app.services import camera_service, camera_test_service
from app.storage import get_storage
from computer_vision.tools.synthetic import EMPTY_SLOT, SlotSpec, make_drawer_photo
from tests.conftest import make_user
from tests.factories import make_device, make_medicine, make_snapshot, put_in_slot, use_temp_storage

AT = datetime(2026, 11, 26, 8, 0, tzinfo=UTC)
JPEG = make_drawer_photo([SlotSpec(10, 8), SlotSpec(10, 10), EMPTY_SLOT, EMPTY_SLOT], seed=11).jpeg


@pytest.fixture
def storage(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "camera_mode", "on")
    monkeypatch.setattr(settings, "vision_counter", "opencv")
    camera_test_service._inspect.cache_clear()
    yield use_temp_storage(monkeypatch, tmp_path)
    get_storage.cache_clear()


@pytest.fixture
def device(db, user, storage):
    user.photo_consent_at = utcnow()
    return make_device(db, owner=user)


def url(device) -> str:
    return f"/api/v1/devices/{device.id}/camera-test"


def test_newest_photo_with_boxes(client, db, user, auth_headers, device, storage):
    put_in_slot(db, device.slots[0], make_medicine(db, user, name="Panadol"), pills=8)
    make_snapshot(db, device, AT, "capture-0001", storage)
    newest = make_snapshot(
        db, device, AT + timedelta(minutes=1), "capture-0002", storage, JPEG, trigger="data_collection"
    )
    body = client.get(url(device), headers=auth_headers).json()
    assert body["problem"] is None
    photo = body["photo"]
    assert photo["snapshot_id"] == str(newest.id)
    assert (photo["aligned"], photo["markers_found"], photo["markers_total"]) == (True, 4, 4)
    first, second, third, _ = photo["slots"]
    assert (first["pills_left"], first["pockets_used"], first["sure"]) == (8, 2, True)
    assert first["medicine_name"] == "Panadol" and second["medicine_name"] is None
    assert [p["full"] for p in first["pills"]].count(True) == 8
    assert all(len(p["outline"]) == 4 for p in first["pills"]) and third["pills"] == []
    assert client.get(photo["url"]).content == JPEG


def test_a_test_photo_never_touches_readings_or_doses(client, db, auth_headers, device, storage):
    snapshot = make_snapshot(db, device, utcnow(), "capture-0001", storage, JPEG, trigger="data_collection")
    camera_service.process_snapshot(db, snapshot)
    assert client.get(url(device), headers=auth_headers).json()["photo"]["slots"]
    assert db.scalar(select(func.count()).select_from(CameraReading)) == 0
    assert db.scalar(select(func.count()).select_from(ScheduleEvent)) == 0


def test_no_photo_yet_and_the_reason(client, db, user, auth_headers, device, monkeypatch):
    assert client.get(url(device), headers=auth_headers).json() == {"problem": None, "photo": None}
    user.photo_consent_at = None
    assert "not allowed photos" in client.get(url(device), headers=auth_headers).json()["problem"]
    monkeypatch.setattr(settings, "camera_mode", "off")
    assert "turned off on the server" in client.get(url(device), headers=auth_headers).json()["problem"]


def test_deleted_and_previous_owner_photos_are_hidden(client, db, auth_headers, device, storage):
    make_snapshot(db, device, AT, "capture-0001", storage, JPEG, status="deleted")
    previous = make_user(db, email="previous@example.com")
    make_snapshot(db, device, AT, "capture-0002", storage, JPEG, user_id=previous.id)
    assert client.get(url(device), headers=auth_headers).json()["photo"] is None


def test_another_users_bottle(client, db, auth_headers, storage):
    other = make_device(db, owner=make_user(db, email="other@example.com"), serial="MC-OTHER-1")
    response = client.get(url(other), headers=auth_headers)
    assert (response.status_code, response.json()["code"]) == (404, "DEVICE_NOT_FOUND")


def test_server_without_the_vision_packages(client, db, auth_headers, device, storage, monkeypatch):
    make_snapshot(db, device, AT, "capture-0001", storage, JPEG)

    def missing(*_args):
        raise ImportError("No module named 'cv2'")

    monkeypatch.setattr(camera_service, "get_counter", missing)
    response = client.get(url(device), headers=auth_headers)
    assert (response.status_code, response.json()["code"]) == (503, "VISION_NOT_READY")
    # What the operator must install belongs in the log, not in a patient's error message: the
    # same path also reports a missing model file, whose text names the server's filesystem.
    detail = response.json()["detail"]
    assert "requirements-vision.txt" not in detail
    assert detail == "The camera test isn't available right now. Try again later."


# ---------------------------------------------------------------- slot positions (drawer without markers)

SPECS = [SlotSpec(4, 3, columns=1), SlotSpec(8, 5), EMPTY_SLOT, SlotSpec(6, 6)]
PRINTED = make_drawer_photo(SPECS, seed=3, hardware_version="drawer-v2", barrel=0.15)
EDGES = [[list(top), list(bottom)] for top, bottom in PRINTED.slot_edges]


@pytest.fixture
def printed(db, device, storage):
    """A bottle with the printed drawer and one photo of it."""
    device.hardware_version = "drawer-v2"
    db.commit()
    return make_snapshot(db, device, AT, "capture-0001", storage, PRINTED.jpeg, trigger="data_collection")


def positions_url(device) -> str:
    return f"/api/v1/devices/{device.id}/camera/slot-positions"


def test_marking_the_slots_makes_the_photo_readable(client, db, auth_headers, device, printed, storage):
    before = client.get(url(device), headers=auth_headers).json()["photo"]
    assert (before["aligned"], before["markers_total"], before["slot_edges"]) == (False, 0, None)
    assert before["error"] == "slot positions not set"
    assert client.get(positions_url(device), headers=auth_headers).json() == {
        "edges": None,
        "guard_markers": 0,
    }

    body = {"snapshot_id": str(printed.id), "edges": EDGES}
    saved = client.put(positions_url(device), headers=auth_headers, json=body)
    assert (saved.status_code, saved.json()) == (200, {"edges": EDGES, "guard_markers": 0})

    after = client.get(url(device), headers=auth_headers).json()["photo"]  # the same photo, read again
    assert (after["aligned"], after["error"], after["slot_edges"]) == (True, None, EDGES)
    assert [(s["pills_left"], s["pockets_used"]) for s in after["slots"]] == [(3, 1), (5, 3), (0, 0), (6, 0)]

    # The worker uses them too, instead of falling back to the drawer rule.
    db.refresh(printed)
    camera_service.process_snapshot(
        db, make_snapshot(db, device, utcnow(), "capture-0002", storage, PRINTED.jpeg)
    )
    assert db.scalar(select(func.count()).select_from(CameraReading)) == 4

    assert client.delete(positions_url(device), headers=auth_headers).status_code == 204
    assert client.get(url(device), headers=auth_headers).json()["photo"]["aligned"] is False


def test_positions_that_do_not_fit_are_refused(client, db, auth_headers, device, printed):
    def put(edges):
        body = {"snapshot_id": str(printed.id), "edges": edges}
        return client.put(positions_url(device), headers=auth_headers, json=body)

    mirrored = [[bottom, top] for top, bottom in EDGES]
    for edges in (EDGES[:4], mirrored, [EDGES[0]] * 5):
        response = put(edges)
        assert (response.status_code, response.json()["code"]) == (400, "SLOT_POSITIONS_INVALID")
    outside = [[[1.2, 0.1], [0.1, 0.9]], *EDGES[1:]]
    assert put(outside).status_code == put([]).status_code == put(EDGES * 7).status_code == 422
    db.refresh(device)
    assert device.slot_positions is None


def test_only_the_owner_marks_and_only_on_their_own_photo(client, db, auth_headers, device, printed, storage):
    stranger = make_user(db, email="stranger@example.com")
    previous = make_snapshot(db, device, AT, "capture-0003", storage, PRINTED.jpeg, user_id=stranger.id)
    missing = make_snapshot(db, device, AT, "capture-0004", storage, PRINTED.jpeg)
    storage.delete(missing.storage_key)
    for snapshot in (previous, missing):
        body = {"snapshot_id": str(snapshot.id), "edges": EDGES}
        response = client.put(positions_url(device), headers=auth_headers, json=body)
        assert (response.status_code, response.json()["code"]) == (404, "PHOTO_NOT_FOUND")

    other = make_device(db, owner=stranger, serial="MC-OTHER-1")
    body = {"snapshot_id": str(printed.id), "edges": EDGES}
    for response in (
        client.get(positions_url(other), headers=auth_headers),
        client.put(positions_url(other), headers=auth_headers, json=body),
        client.delete(positions_url(other), headers=auth_headers),
    ):
        assert (response.status_code, response.json()["code"]) == (404, "DEVICE_NOT_FOUND")
    assert client.get(positions_url(device)).status_code == 401


def test_marking_on_a_photo_that_is_not_a_picture(client, db, auth_headers, device, printed, storage):
    broken = make_snapshot(db, device, AT, "capture-0005", storage, b"\xff\xd8\xff broken")
    body = {"snapshot_id": str(broken.id), "edges": EDGES}
    response = client.put(positions_url(device), headers=auth_headers, json=body)
    assert (response.status_code, response.json()["code"]) == (400, "SLOT_POSITIONS_INVALID")


def test_the_next_owner_starts_without_slot_positions(client, db, user, auth_headers, device):
    marked = {"edges": EDGES, "guards": {}}
    device.slot_positions = marked
    db.commit()
    assert client.delete(f"/api/v1/devices/{device.id}", headers=auth_headers).status_code == 204
    db.refresh(device)
    assert device.slot_positions is None

    device.slot_positions = marked  # released another way: the owner's account was deleted
    device.pairing_code_hash = hash_token("123456")
    db.commit()
    body = {"serial_number": device.serial_number, "pairing_code": "123456"}
    assert client.post("/api/v1/devices/pair", headers=auth_headers, json=body).status_code == 200
    db.refresh(device)
    assert device.slot_positions is None
