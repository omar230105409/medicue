"""The patient's photos behind a dose, and the signed links that serve them."""

from datetime import UTC, datetime, timedelta
from urllib.parse import urlparse

import httpx
import pytest
import time_machine

from app.config import settings
from app.models import ScheduleEvent
from app.services import snapshot_service
from app.storage import StorageError, SupabaseStorage, get_storage
from tests.conftest import PASSWORD, make_user
from tests.factories import (
    JPEG_BYTES,
    link_reading_to_dose,
    make_dose_log,
    make_link,
    make_reading,
    make_slot_schedule,
    make_snapshot,
    use_temp_storage,
)

DOSE_AT = datetime(2026, 11, 26, 8, 0, tzinfo=UTC)


@pytest.fixture
def storage(monkeypatch, tmp_path):
    yield use_temp_storage(monkeypatch, tmp_path)
    get_storage.cache_clear()


@pytest.fixture
def dose(db, user):
    schedule = make_slot_schedule(db, user, serial="MC-PHOTO-0001")
    return make_dose_log(db, schedule, DOSE_AT, status="taken")


def photo_of(db, dose, storage, capture_id, minutes, linked=True, **extra):
    """A photo taken `minutes` after the dose time, with readings for slots 1 and 2 (slot 1 linked)."""
    device = dose.schedule.slot.device
    snapshot = make_snapshot(db, device, DOSE_AT + timedelta(minutes=minutes), capture_id, storage, **extra)
    reading = make_reading(db, snapshot, slot_number=1, pills_left=9)
    make_reading(
        db, snapshot, slot_number=2, pills_left=None, pockets_used=None, strip_side="none", confidence=0.4
    )
    if linked:
        link_reading_to_dose(db, reading, dose, snapshot.captured_at)
    return snapshot


def login(client, person) -> dict[str, str]:
    response = client.post("/api/v1/auth/login", json={"email": person.email, "password": PASSWORD})
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def photos_url(dose) -> str:
    return f"/api/v1/doses/{dose.id}/photos"


def test_patient_sees_the_photos_of_a_dose(frozen_now, client, db, user, auth_headers, storage, dose):
    second = photo_of(db, dose, storage, "capture-0002", minutes=5)
    first = photo_of(db, dose, storage, "capture-0001", minutes=1)
    photo_of(db, dose, storage, "capture-unlinked", minutes=2, linked=False)
    photo_of(db, dose, storage, "capture-deleted", minutes=3, status="deleted")

    response = client.get(photos_url(dose), headers=auth_headers)
    assert response.status_code == 200, response.text
    photos = response.json()
    assert [p["snapshot_id"] for p in photos] == [str(first.id), str(second.id)]  # oldest first
    assert photos[0]["captured_at"] == "2026-11-26T08:01:00Z"
    assert photos[0]["expires_at"] == "2026-11-26T10:05:00Z"  # snapshot_signed_url_seconds = 300
    assert photos[0]["readings"] == [
        {"slot_number": 1, "pills_left": 9, "pockets_used": 1, "strip_side": "front", "confidence": 0.93},
        {"slot_number": 2, "pills_left": None, "pockets_used": None, "strip_side": "none", "confidence": 0.4},
    ]

    url = photos[0]["url"]
    assert url.startswith("http://testserver/api/v1/snapshots/file?token=")
    image = client.get(url)
    assert image.status_code == 200
    assert image.headers["content-type"] == "image/jpeg"
    assert image.headers["cache-control"] == "private, no-store"
    assert image.content == JPEG_BYTES


def test_a_dose_without_photos(client, db, user, auth_headers, storage, dose):
    assert client.get(photos_url(dose), headers=auth_headers).json() == []


def test_photos_of_another_dose_are_not_shown(client, db, user, auth_headers, storage, dose):
    other = make_dose_log(db, dose.schedule, DOSE_AT + timedelta(hours=12))
    photo_of(db, other, storage, "capture-other", minutes=720)
    assert client.get(photos_url(dose), headers=auth_headers).json() == []
    assert len(client.get(photos_url(other), headers=auth_headers).json()) == 1


def test_one_photo_linked_twice_is_listed_once(client, db, user, auth_headers, storage, dose):
    snapshot = photo_of(db, dose, storage, "capture-0001", minutes=1)
    link_reading_to_dose(db, snapshot.readings[1], dose, snapshot.captured_at, type="strip_unreadable")
    assert len(client.get(photos_url(dose), headers=auth_headers).json()) == 1


def pressed(db, dose, minutes=0):
    """CONFIRM recorded the dose `minutes` after its time: the bottle's drawer_opened event."""
    dose.source, dose.taken_at = "device", DOSE_AT + timedelta(minutes=minutes)
    device = dose.schedule.slot.device
    db.add(ScheduleEvent(device_id=device.id, type="drawer_opened", occurred_at=dose.taken_at))
    db.commit()


def test_the_photo_after_confirm_belongs_to_the_dose(client, db, user, auth_headers, storage, dose):
    """CAMERA_MODE=shadow: the camera matches no doses, but "See photo" shows the photo of that press."""
    pressed(db, dose)
    photo_of(db, dose, storage, "capture-before", minutes=-1, linked=False)
    photo_of(db, dose, storage, "capture-test", minutes=0.1, linked=False, trigger="data_collection")
    photo = photo_of(db, dose, storage, "capture-0001", minutes=0.2, linked=False)
    photo_of(db, dose, storage, "capture-0002", minutes=2, linked=False)
    photos = client.get(photos_url(dose), headers=auth_headers).json()
    assert [p["snapshot_id"] for p in photos] == [str(photo.id)]


@pytest.mark.parametrize("minutes", [2, 6])
def test_a_later_photo_is_not_shown_for_the_dose(client, db, user, auth_headers, storage, dose, minutes):
    """Its own photo never arrived. The next one was taken after the next press, or much later."""
    pressed(db, dose)
    if minutes < 5:
        opened = DOSE_AT + timedelta(minutes=1)
        db.add(
            ScheduleEvent(device_id=dose.schedule.slot.device_id, type="drawer_opened", occurred_at=opened)
        )
        db.commit()
    photo_of(db, dose, storage, "capture-0001", minutes=minutes, linked=False)
    assert client.get(photos_url(dose), headers=auth_headers).json() == []


def test_only_the_patient_can_see_the_photos(client, db, user, storage, dose):
    photo_of(db, dose, storage, "capture-0001", minutes=1)
    carer = make_user(db, email="carer@example.com", role=2)
    make_link(db, user, carer)
    stranger = make_user(db, email="stranger@example.com")
    for person in (carer, stranger):
        response = client.get(photos_url(dose), headers=login(client, person))
        assert (response.status_code, response.json()["code"]) == (404, "DOSE_NOT_FOUND")


def test_unknown_dose(client, auth_headers, storage):
    response = client.get("/api/v1/doses/00000000-0000-4000-8000-000000000000/photos", headers=auth_headers)
    assert (response.status_code, response.json()["code"]) == (404, "DOSE_NOT_FOUND")


def test_photos_taken_for_a_previous_owner_are_hidden(client, db, user, auth_headers, storage, dose):
    previous = make_user(db, email="previous@example.com")
    photo_of(db, dose, storage, "capture-0001", minutes=1, user_id=previous.id)
    assert client.get(photos_url(dose), headers=auth_headers).json() == []


def test_storage_outage_while_signing(client, db, user, auth_headers, storage, dose, monkeypatch):
    photo_of(db, dose, storage, "capture-0001", minutes=1)

    def broken(*_args):
        raise StorageError("down")

    monkeypatch.setattr(storage, "signed_url", broken)
    response = client.get(photos_url(dose), headers=auth_headers)
    assert (response.status_code, response.json()["code"]) == (503, "STORAGE_UNAVAILABLE")


def test_supabase_links_point_at_the_bucket(client, db, user, auth_headers, dose, monkeypatch):
    def sign(request: httpx.Request) -> httpx.Response:
        bucket_and_key = request.url.path.removeprefix("/storage/v1/object/sign/")
        return httpx.Response(200, json={"signedURL": f"/object/sign/{bucket_and_key}?token=t"})

    bucket = SupabaseStorage("https://p.supabase.co", "key", "bottle-snapshots", httpx.MockTransport(sign))
    monkeypatch.setattr(snapshot_service, "get_storage", lambda: bucket)
    snapshot = photo_of(db, dose, None, "capture-0001", minutes=1)
    (photo,) = client.get(photos_url(dose), headers=auth_headers).json()
    expected = f"https://p.supabase.co/storage/v1/object/sign/bottle-snapshots/{snapshot.storage_key}?token=t"
    assert photo["url"] == expected


# ---------------------------------------------------------------- the file route


def file_url(client, auth_headers, dose) -> str:
    return client.get(photos_url(dose), headers=auth_headers).json()[0]["url"]


def test_file_link_without_token(client):
    response = client.get("/api/v1/snapshots/file")
    assert (response.status_code, response.json()["code"]) == (401, "NOT_AUTHENTICATED")


def test_forged_file_link(client, storage):
    response = client.get("/api/v1/snapshots/file", params={"token": "forged"})
    assert (response.status_code, response.json()["code"]) == (401, "PHOTO_LINK_INVALID")


def test_file_link_expires(frozen_now, client, db, user, auth_headers, storage, dose):
    photo_of(db, dose, storage, "capture-0001", minutes=1)
    url = file_url(client, auth_headers, dose)
    with time_machine.travel(frozen_now + timedelta(seconds=settings.snapshot_signed_url_seconds + 1)):
        response = client.get(url)
    assert (response.status_code, response.json()["code"]) == (401, "PHOTO_LINK_INVALID")


def test_file_link_after_the_photo_was_deleted(client, db, user, auth_headers, storage, dose):
    snapshot = photo_of(db, dose, storage, "capture-0001", minutes=1)
    url = file_url(client, auth_headers, dose)
    storage.delete(snapshot.storage_key)
    response = client.get(url)
    assert (response.status_code, response.json()["code"]) == (404, "PHOTO_NOT_FOUND")


def test_file_route_serves_nothing_when_photos_are_in_supabase(client, db, user, auth_headers, storage, dose):
    photo_of(db, dose, storage, "capture-0001", minutes=1)
    path = urlparse(file_url(client, auth_headers, dose))
    bucket = SupabaseStorage("https://p.supabase.co", "key", "b", httpx.MockTransport(lambda r: None))
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(snapshot_service, "get_storage", lambda: bucket)
        response = client.get(f"{path.path}?{path.query}")
    assert (response.status_code, response.json()["code"]) == (404, "PHOTO_NOT_FOUND")
