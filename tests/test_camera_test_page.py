"""GET /devices/{id}/camera-test: the newest photo with the slot and pill outlines."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select

from app.config import settings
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
