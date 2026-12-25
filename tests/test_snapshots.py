"""Photo upload from the bottle, camera_active in /schedule, consent, retention and account deletion."""

import hashlib
import io
import uuid
from datetime import UTC, datetime, timedelta

import pytest
import time_machine
from sqlalchemy import select

from app.config import settings
from app.core.rate_limit import limiter
from app.models import Device, DeviceSnapshot, User
from app.services import snapshot_service
from app.storage import StorageError, get_storage
from tests.conftest import make_user
from tests.factories import (
    DEVICE_SECRET,
    JPEG_BYTES,
    make_device,
    make_reading,
    make_snapshot,
    use_temp_storage,
)

API = "/api/v1/device-api"
DEV = {"X-Device-Serial": "MC-TEST-0001", "X-Device-Secret": DEVICE_SECRET}
CAPTURED = datetime(2026, 11, 26, 9, 58, 30, tzinfo=UTC)


@pytest.fixture
def storage(monkeypatch, tmp_path):
    yield use_temp_storage(monkeypatch, tmp_path)
    get_storage.cache_clear()


@pytest.fixture
def camera_on(monkeypatch):
    monkeypatch.setattr(settings, "camera_mode", "shadow")


def consent(db, user: User) -> User:
    user.photo_consent_at = datetime(2026, 11, 1, tzinfo=UTC)
    db.commit()
    return user


@pytest.fixture
def bottle(db, user) -> Device:
    """A paired bottle whose owner allowed photos."""
    consent(db, user)
    return make_device(db, owner=user)


def upload(client, capture_id="capture-0001", data=JPEG_BYTES, headers=DEV, **form):
    fields = {"capture_id": capture_id, "captured_at": "2026-11-26T09:58:30Z", "trigger": "drawer_closed"}
    fields.update(form)
    return client.post(
        f"{API}/snapshots", headers=headers, data=fields, files={"image": ("snap.jpg", data, "image/jpeg")}
    )


# ---------------------------------------------------------------- upload


def test_upload_stores_the_photo_and_queues_it(frozen_now, client, db, storage, camera_on, bottle, user):
    response = upload(client)
    assert response.status_code == 202, response.text
    body = response.json()
    assert body["status"] == "queued"

    snapshot = db.get(DeviceSnapshot, uuid.UUID(body["snapshot_id"]))
    assert snapshot.storage_key == f"{bottle.id}/2026/11/26/capture-0001.jpg"
    assert (snapshot.device_id, snapshot.user_id, snapshot.capture_id) == (bottle.id, user.id, "capture-0001")
    assert (snapshot.status, snapshot.trigger, snapshot.captured_at) == ("queued", "drawer_closed", CAPTURED)
    assert snapshot.size_bytes == len(JPEG_BYTES)
    assert snapshot.sha256 == hashlib.sha256(JPEG_BYTES).hexdigest()
    assert storage.get(snapshot.storage_key) == JPEG_BYTES


def test_upload_works_in_on_mode_and_for_data_collection(client, db, storage, monkeypatch, bottle):
    monkeypatch.setattr(settings, "camera_mode", "on")
    response = upload(client, trigger="data_collection", captured_at="2026-11-26T23:30:00-03:00")
    assert response.status_code == 202, response.text
    snapshot = db.get(DeviceSnapshot, uuid.UUID(response.json()["snapshot_id"]))
    assert snapshot.trigger == "data_collection"
    assert snapshot.storage_key.endswith("/2026/11/27/capture-0001.jpg")  # dated in UTC


def test_camera_mode_off_rejects_uploads(client, db, storage, monkeypatch, bottle):
    monkeypatch.setattr(settings, "camera_mode", "off")
    response = upload(client)
    assert (response.status_code, response.json()["code"]) == (409, "CAMERA_OFF")


def test_camera_disabled_on_the_bottle(client, db, storage, camera_on, bottle):
    bottle.camera_enabled = False
    db.commit()
    response = upload(client)
    assert (response.status_code, response.json()["code"]) == (409, "CAMERA_DISABLED")


def test_unpaired_bottle_cannot_upload(client, db, storage, camera_on):
    make_device(db)
    response = upload(client)
    assert (response.status_code, response.json()["code"]) == (409, "DEVICE_NOT_PAIRED")


def test_owner_without_photo_consent(client, db, storage, camera_on, user):
    make_device(db, owner=user)
    response = upload(client)
    assert (response.status_code, response.json()["code"]) == (409, "PHOTO_CONSENT_MISSING")
    assert db.scalar(select(DeviceSnapshot)) is None


@pytest.mark.parametrize(
    "form",
    [
        {"capture_id": "short"},
        {"capture_id": "has space 123"},
        {"capture_id": "x" * 65},
        {"capture_id": "../../etc/passwd"},
        {"captured_at": "2026-11-26T09:58:30"},  # no timezone
        {"captured_at": "yesterday"},
        {"trigger": "lid_opened"},
    ],
)
def test_invalid_form_fields(client, db, storage, camera_on, bottle, form):
    response = upload(client, **form)
    assert (response.status_code, response.json()["code"]) == (422, "VALIDATION_ERROR")


def test_image_is_required(client, db, storage, camera_on, bottle):
    data = {"capture_id": "capture-0001", "captured_at": "2026-11-26T09:58:30Z", "trigger": "drawer_closed"}
    response = client.post(f"{API}/snapshots", headers=DEV, data=data)
    assert response.status_code == 422


def test_too_large(client, db, storage, camera_on, bottle, monkeypatch):
    monkeypatch.setattr(settings, "snapshot_max_bytes", len(JPEG_BYTES))
    assert upload(client, capture_id="exact-size").status_code == 202
    response = upload(client, capture_id="one-byte-more", data=JPEG_BYTES + b"\x00")
    assert (response.status_code, response.json()["code"]) == (413, "SNAPSHOT_TOO_LARGE")


def test_reads_at_most_one_byte_over_the_limit(db, storage, camera_on, bottle, monkeypatch):
    monkeypatch.setattr(settings, "snapshot_max_bytes", 100)

    class Recording(io.BytesIO):
        sizes: list[int] = []

        def read(self, size=-1):
            self.sizes.append(size)
            return super().read(size)

    image = Recording(JPEG_BYTES + b"\x00" * 10_000)
    with pytest.raises(snapshot_service.SnapshotTooLarge):
        snapshot_service.save_snapshot(
            db, bottle, capture_id="capture-big", captured_at=CAPTURED, trigger="drawer_closed", image=image
        )
    assert image.sizes == [101]


@pytest.mark.parametrize("data", [b"\x89PNG\r\n\x1a\nrest", b"", b"\xff\xd8"])
def test_not_a_jpeg(client, db, storage, camera_on, bottle, data):
    response = upload(client, data=data)
    assert (response.status_code, response.json()["code"]) == (415, "NOT_A_JPEG")


def test_photo_dated_in_the_future_is_refused(frozen_now, client, db, storage, camera_on, bottle):
    ahead = (frozen_now + timedelta(minutes=5, seconds=1)).isoformat()
    response = upload(client, captured_at=ahead)
    assert (response.status_code, response.json()["code"]) == (400, "CAPTURED_AT_IN_FUTURE")
    assert db.scalar(select(DeviceSnapshot)) is None

    small_drift = (frozen_now + timedelta(minutes=5)).isoformat()
    assert upload(client, captured_at=small_drift).status_code == 202


def test_duplicate_capture_returns_the_existing_snapshot(client, db, storage, camera_on, bottle):
    first = upload(client).json()["snapshot_id"]
    response = upload(client)
    assert response.status_code == 409
    assert response.json() == {
        "detail": "This photo was already received.",
        "code": "DUPLICATE_SNAPSHOT",
        "snapshot_id": first,
    }
    assert len(db.scalars(select(DeviceSnapshot)).all()) == 1


def test_same_capture_id_on_another_bottle_is_fine(client, db, storage, camera_on, bottle, user):
    make_device(db, owner=user, serial="MC-TEST-0002")
    assert upload(client).status_code == 202
    other = {"X-Device-Serial": "MC-TEST-0002", "X-Device-Secret": DEVICE_SECRET}
    assert upload(client, headers=other).status_code == 202


def test_parallel_duplicate_is_caught_by_the_unique_key(db, storage, camera_on, bottle, monkeypatch):
    stored = make_snapshot(db, bottle, CAPTURED, capture_id="capture-race")
    answers = iter([None, stored.id])  # the pre-check misses the row the parallel upload just committed
    monkeypatch.setattr(snapshot_service, "_existing_id", lambda *_: next(answers))
    with pytest.raises(snapshot_service.DuplicateSnapshot) as error:
        snapshot_service.save_snapshot(
            db,
            bottle,
            capture_id="capture-race",
            captured_at=CAPTURED,
            trigger="drawer_closed",
            image=io.BytesIO(JPEG_BYTES),
        )
    assert error.value.extra == {"snapshot_id": str(stored.id)}


def test_storage_failure_leaves_no_row(client, db, storage, camera_on, bottle, monkeypatch):
    def broken_put(*_args, **_kwargs):
        raise StorageError("bucket unavailable")

    monkeypatch.setattr(storage, "put", broken_put)
    response = upload(client)
    assert (response.status_code, response.json()["code"]) == (503, "STORAGE_UNAVAILABLE")
    assert db.scalar(select(DeviceSnapshot)) is None

    monkeypatch.delattr(storage, "put")  # storage is back: the bottle's retry succeeds
    assert upload(client).status_code == 202


def test_upload_needs_device_credentials(client, db, storage, camera_on, bottle):
    response = upload(client, headers={**DEV, "X-Device-Secret": "wrong"})
    assert (response.status_code, response.json()["code"]) == (401, "DEVICE_AUTH_FAILED")


@pytest.fixture
def rate_limits_on():
    limiter.reset()
    limiter.enabled = True
    yield
    limiter.enabled = False
    limiter.reset()


def test_uploads_are_rate_limited_per_bottle(rate_limits_on, client, db, storage, camera_on, bottle, user):
    make_device(db, owner=user, serial="MC-TEST-0002")
    codes = [upload(client, capture_id=f"capture-{n:04d}").status_code for n in range(11)]
    assert codes == [202] * 10 + [429]
    assert upload(client, capture_id="capture-late").json()["code"] == "RATE_LIMITED"
    # Same IP, other bottle: its own budget.
    other = {"X-Device-Serial": "MC-TEST-0002", "X-Device-Secret": DEVICE_SECRET}
    assert upload(client, capture_id="capture-other", headers=other).status_code == 202


# ---------------------------------------------------------------- camera_active in /schedule


def test_schedule_tells_the_bottle_when_to_take_photos(client, db, user, monkeypatch):
    device = make_device(db, owner=user)

    def active() -> bool:
        return client.get(f"{API}/schedule", headers=DEV).json()["camera_active"]

    monkeypatch.setattr(settings, "camera_mode", "shadow")
    assert active() is False  # no consent yet
    consent(db, user)
    assert active() is True
    device.camera_enabled = False
    db.commit()
    assert active() is False
    device.camera_enabled = True
    db.commit()
    monkeypatch.setattr(settings, "camera_mode", "off")
    assert active() is False


def test_unpaired_bottle_takes_no_photos(client, db, monkeypatch):
    monkeypatch.setattr(settings, "camera_mode", "on")
    make_device(db)
    assert client.get(f"{API}/schedule", headers=DEV).json()["camera_active"] is False


# ---------------------------------------------------------------- retention


def test_purge_deletes_old_photos_and_keeps_readings(db, storage, bottle):
    now = datetime(2026, 11, 26, 10, 0, tzinfo=UTC)
    old = make_snapshot(db, bottle, now - timedelta(days=7, minutes=1), "capture-old", storage, status="done")
    recent = make_snapshot(db, bottle, now - timedelta(days=6, hours=23), "capture-new", storage)
    reading = make_reading(db, old)
    gone = make_snapshot(db, bottle, now - timedelta(days=30), "capture-gone", status="deleted")

    assert snapshot_service.purge_old_snapshots(db, now=now) == 1
    db.commit()
    db.refresh(old)
    assert (old.status, old.deleted_at) == ("deleted", now)
    assert old.readings == [reading]
    assert not (storage.root / old.storage_key).exists()
    assert storage.get(recent.storage_key) == JPEG_BYTES
    assert db.get(DeviceSnapshot, recent.id).status == "queued"
    assert db.get(DeviceSnapshot, gone.id).deleted_at is None  # already deleted: untouched

    assert snapshot_service.purge_old_snapshots(db, now=now) == 0  # idempotent


def test_purge_skips_items_storage_cannot_delete(frozen_now, db, storage, bottle, monkeypatch, caplog):
    first = make_snapshot(db, bottle, frozen_now - timedelta(days=9), "capture-aaa1", storage)
    second = make_snapshot(db, bottle, frozen_now - timedelta(days=8), "capture-bbb2", storage)
    real_delete = storage.delete

    def flaky_delete(key):
        if key == first.storage_key:
            raise StorageError("timeout")
        real_delete(key)

    monkeypatch.setattr(storage, "delete", flaky_delete)
    assert snapshot_service.purge_old_snapshots(db) == 1
    assert (first.status, second.status) == ("queued", "deleted")
    assert "will retry" in caplog.text


def test_purge_uses_the_arrival_time_when_the_bottle_clock_was_wrong(db, storage, bottle):
    """A photo dated in the future must not outlive the retention period."""
    now = datetime(2026, 11, 26, 10, 0, tzinfo=UTC)
    future = now + timedelta(days=3650)
    old = make_snapshot(
        db, bottle, future, "capture-old", storage, received_at=now - timedelta(days=7, minutes=1)
    )
    recent = make_snapshot(
        db, bottle, future, "capture-new", storage, received_at=now - timedelta(days=6, hours=23)
    )

    assert snapshot_service.purge_old_snapshots(db, now=now) == 1
    assert (old.status, recent.status) == ("deleted", "queued")
    assert not (storage.root / old.storage_key).exists()


# ---------------------------------------------------------------- consent and account deletion


def test_photo_consent_can_be_given_and_withdrawn(frozen_now, client, db, storage, user, auth_headers):
    assert client.get("/api/v1/users/me", headers=auth_headers).json()["photo_consent_at"] is None

    given = client.patch("/api/v1/users/me", headers=auth_headers, json={"photo_consent": True}).json()
    assert given["photo_consent_at"] == "2026-11-26T10:00:00Z"

    device = make_device(db, owner=user)
    snapshot = make_snapshot(db, device, frozen_now, "capture-0001", storage)
    with time_machine.travel(frozen_now + timedelta(minutes=10), tick=False):
        again = client.patch("/api/v1/users/me", headers=auth_headers, json={"photo_consent": True}).json()
    assert again["photo_consent_at"] == "2026-11-26T10:00:00Z"  # repeating keeps the original date
    unchanged = client.patch("/api/v1/users/me", headers=auth_headers, json={"photo_consent": None}).json()
    assert unchanged["photo_consent_at"] == "2026-11-26T10:00:00Z"

    withdrawn = client.patch("/api/v1/users/me", headers=auth_headers, json={"photo_consent": False})
    assert withdrawn.status_code == 200
    assert withdrawn.json()["photo_consent_at"] is None
    db.refresh(snapshot)
    assert (snapshot.status, snapshot.deleted_at) == ("deleted", frozen_now)
    assert not (storage.root / snapshot.storage_key).exists()


def test_account_deletion_removes_photos_from_storage(client, db, storage, user, auth_headers):
    device = make_device(db, owner=user)
    snapshot = make_snapshot(db, device, CAPTURED, "capture-0001", storage)
    other_owner = make_user(db, email="other@example.com")
    other = make_snapshot(
        db, make_device(db, owner=other_owner, serial="MC-TEST-0002"), CAPTURED, "c-other-1", storage
    )

    assert client.delete("/api/v1/users/me", headers=auth_headers).status_code == 204
    assert not (storage.root / snapshot.storage_key).exists()
    assert (
        db.scalar(select(DeviceSnapshot.id).where(DeviceSnapshot.id == snapshot.id)) is None
    )  # gone with the account
    assert storage.get(other.storage_key) == JPEG_BYTES


def test_account_without_photos_is_deleted_even_without_storage(client, db, user, auth_headers, monkeypatch):
    def no_storage():
        raise RuntimeError("STORAGE_BACKEND=supabase needs SUPABASE_URL")

    monkeypatch.setattr(snapshot_service, "get_storage", no_storage)
    assert client.delete("/api/v1/users/me", headers=auth_headers).status_code == 204
    assert db.get(User, user.id) is None


@pytest.mark.parametrize("broken", ["no_storage", "delete_fails"])
def test_account_is_kept_when_its_photos_cannot_be_deleted(
    client, db, storage, user, auth_headers, monkeypatch, caplog, broken
):
    device = make_device(db, owner=user)
    snapshot = make_snapshot(db, device, CAPTURED, "capture-0001", storage)
    if broken == "no_storage":

        def no_storage():
            raise RuntimeError("STORAGE_BACKEND=supabase needs SUPABASE_URL")

        monkeypatch.setattr(snapshot_service, "get_storage", no_storage)
    else:

        def fail(key):
            raise StorageError("Supabase Storage unreachable")

        monkeypatch.setattr(storage, "delete", fail)

    response = client.delete("/api/v1/users/me", headers=auth_headers)
    assert response.status_code == 503 and response.json()["code"] == "STORAGE_UNAVAILABLE"
    db.expire_all()
    assert db.get(User, user.id) is not None
    assert db.get(DeviceSnapshot, snapshot.id).status != "deleted"
    assert "not deleted" in caplog.text or "will retry" in caplog.text


# ---------------------------------------------------------------- bottle camera switch in the app


def test_device_shows_and_switches_the_camera(client, db, user, auth_headers):
    device = make_device(db, owner=user)
    url = f"/api/v1/devices/{device.id}"
    out = client.get(url, headers=auth_headers).json()
    assert (out["hardware_version"], out["camera_enabled"]) == ("drawer-v1", True)

    off = client.patch(url, headers=auth_headers, json={"camera_enabled": False}).json()
    assert (off["camera_enabled"], off["name"]) == (False, "My bottle")
    both = client.patch(url, headers=auth_headers, json={"name": "Kitchen", "camera_enabled": True}).json()
    assert (both["camera_enabled"], both["name"]) == (True, "Kitchen")

    empty = client.patch(url, headers=auth_headers, json={})
    assert (empty.status_code, empty.json()["code"]) == (422, "VALIDATION_ERROR")
