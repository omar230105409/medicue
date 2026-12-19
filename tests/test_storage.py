"""Photo storage backends: local disk (with signed API links) and Supabase Storage (mocked HTTP)."""

import json
import uuid
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlparse

import httpx
import jwt
import pytest

from app.config import settings
from app.core.security import create_access_token
from app.exceptions import Unauthorized
from app.storage import (
    LOCAL_FILE_PATH,
    LocalStorage,
    ObjectNotFound,
    StorageError,
    SupabaseStorage,
    check_key,
    get_storage,
    make_file_token,
    read_file_token,
)

KEY = "0f1e2d3c-0000-4000-8000-000000000001/2026/11/26/capture-0001.jpg"
SUPABASE_URL = "https://project.supabase.co"
SERVICE_KEY = "service-role-key"


@pytest.fixture(autouse=True)
def fresh_storage_cache():
    get_storage.cache_clear()
    yield
    get_storage.cache_clear()


# ---------------------------------------------------------------- keys


@pytest.mark.parametrize(
    "key",
    [
        "",
        "../etc/passwd",
        "a/../b",
        "/abs/path.jpg",
        "a\\b.jpg",
        "C:/x.jpg",
        ".hidden",
        "a//b",
        "a/./b",
        "a b",
    ],
)
def test_unsafe_keys_are_rejected(key, tmp_path):
    with pytest.raises(StorageError):
        check_key(key)
    with pytest.raises(StorageError):
        LocalStorage(tmp_path).put(key, b"x")


def test_safe_keys_pass():
    assert check_key(KEY) == KEY
    assert check_key("a.b-c_d") == "a.b-c_d"


# ---------------------------------------------------------------- local disk


def test_local_put_get_delete(tmp_path):
    storage = LocalStorage(tmp_path)
    storage.put(KEY, b"\xff\xd8\xffdata")
    assert (tmp_path / KEY).read_bytes() == b"\xff\xd8\xffdata"
    assert storage.get(KEY) == b"\xff\xd8\xffdata"
    storage.delete(KEY)
    assert not (tmp_path / KEY).exists()
    storage.delete(KEY)  # deleting a missing key is not an error
    with pytest.raises(ObjectNotFound):
        storage.get(KEY)


def test_local_signed_url_carries_a_token_for_that_key(tmp_path):
    url = LocalStorage(tmp_path).signed_url(KEY, 300)
    parsed = urlparse(url)
    assert parsed.path == LOCAL_FILE_PATH
    assert not parsed.netloc  # relative: the router makes it absolute
    assert read_file_token(parse_qs(parsed.query)["token"][0]) == KEY

    absolute = LocalStorage(tmp_path, base_url="https://api.example.com/").signed_url(KEY, 300)
    assert absolute.startswith(f"https://api.example.com{LOCAL_FILE_PATH}?token=")


def test_file_token_expires():
    token = make_file_token(KEY, 300, now=datetime.now(UTC) - timedelta(seconds=301))
    with pytest.raises(Unauthorized) as error:
        read_file_token(token)
    assert error.value.code == "PHOTO_LINK_INVALID"


@pytest.mark.parametrize(
    "token",
    [
        "not-a-jwt",
        create_access_token(uuid.uuid4(), 1),  # a login token is not a photo link
    ],
)
def test_other_tokens_are_not_photo_links(token):
    with pytest.raises(Unauthorized) as error:
        read_file_token(token)
    assert error.value.code == "PHOTO_LINK_INVALID"


def test_file_token_with_a_non_text_key_is_rejected():
    exp = datetime.now(UTC) + timedelta(minutes=5)
    token = jwt.encode({"type": "snapshot_file", "key": 42, "exp": exp}, settings.jwt_secret, "HS256")
    with pytest.raises(Unauthorized):
        read_file_token(token)


def test_file_token_signed_with_another_secret_is_rejected():
    exp = datetime.now(UTC) + timedelta(minutes=5)
    token = jwt.encode({"type": "snapshot_file", "key": KEY, "exp": exp}, "x" * 40, "HS256")
    with pytest.raises(Unauthorized):
        read_file_token(token)


# ---------------------------------------------------------------- Supabase Storage (no network)


class FakeSupabase:
    """Records requests and answers like Supabase Storage."""

    def __init__(self, status: int = 200, body=None, content: bytes = b""):
        self.requests: list[httpx.Request] = []
        self.status, self.body, self.content = status, body, content

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.body is not None:
            return httpx.Response(self.status, json=self.body)
        return httpx.Response(self.status, content=self.content)

    def storage(self) -> SupabaseStorage:
        return SupabaseStorage(SUPABASE_URL + "/", SERVICE_KEY, "bottle-snapshots", httpx.MockTransport(self))


def test_supabase_put():
    fake = FakeSupabase(body={"Key": f"bottle-snapshots/{KEY}"})
    fake.storage().put(KEY, b"\xff\xd8\xffjpeg")
    (request,) = fake.requests
    assert request.method == "POST"
    assert str(request.url) == f"{SUPABASE_URL}/storage/v1/object/bottle-snapshots/{KEY}"
    assert request.headers["Authorization"] == f"Bearer {SERVICE_KEY}"
    assert request.headers["apikey"] == SERVICE_KEY
    assert request.headers["x-upsert"] == "true"  # a resend after a failed commit
    assert request.headers["Content-Type"] == "image/jpeg"
    assert request.content == b"\xff\xd8\xffjpeg"


def test_supabase_get():
    fake = FakeSupabase(content=b"\xff\xd8\xffjpeg")
    assert fake.storage().get(KEY) == b"\xff\xd8\xffjpeg"
    (request,) = fake.requests
    assert (request.method, request.url.path) == ("GET", f"/storage/v1/object/bottle-snapshots/{KEY}")


def test_supabase_get_missing_and_errors():
    with pytest.raises(ObjectNotFound):
        FakeSupabase(status=404, body={"error": "not_found"}).storage().get(KEY)
    with pytest.raises(StorageError) as error:
        FakeSupabase(status=500, body={"error": "boom"}).storage().get(KEY)
    assert not isinstance(error.value, ObjectNotFound)


def test_supabase_unreachable():
    def refuse(request):
        raise httpx.ConnectError("connection refused", request=request)

    storage = SupabaseStorage(SUPABASE_URL, SERVICE_KEY, "bottle-snapshots", httpx.MockTransport(refuse))
    with pytest.raises(StorageError, match="unreachable"):
        storage.put(KEY, b"x")


def test_supabase_delete():
    fake = FakeSupabase(body=[{"name": KEY}])
    fake.storage().delete(KEY)
    (request,) = fake.requests
    assert (request.method, request.url.path) == ("DELETE", "/storage/v1/object/bottle-snapshots")
    assert json.loads(request.content) == {"prefixes": [KEY]}
    FakeSupabase(status=404, body={"error": "not_found"}).storage().delete(KEY)  # already gone: fine
    with pytest.raises(StorageError):
        FakeSupabase().storage().delete("../escape")


def test_supabase_signed_url():
    fake = FakeSupabase(body={"signedURL": f"/object/sign/bottle-snapshots/{KEY}?token=abc"})
    url = fake.storage().signed_url(KEY, 300)
    assert url == f"{SUPABASE_URL}/storage/v1/object/sign/bottle-snapshots/{KEY}?token=abc"
    (request,) = fake.requests
    assert (request.method, request.url.path) == ("POST", f"/storage/v1/object/sign/bottle-snapshots/{KEY}")
    assert json.loads(request.content) == {"expiresIn": 300}


def test_supabase_signed_url_without_url_is_an_error():
    with pytest.raises(StorageError, match="signedURL"):
        FakeSupabase(body={"error": "?"}).storage().signed_url(KEY, 300)


# ---------------------------------------------------------------- choosing the backend


def test_get_storage_local_by_default_and_cached(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "storage_backend", "local")
    monkeypatch.setattr(settings, "storage_local_dir", tmp_path)
    storage = get_storage()
    assert isinstance(storage, LocalStorage)
    assert storage.root == tmp_path.resolve()
    assert get_storage() is storage


def test_get_storage_supabase(monkeypatch):
    monkeypatch.setattr(settings, "storage_backend", "supabase")
    monkeypatch.setattr(settings, "supabase_url", SUPABASE_URL)
    monkeypatch.setattr(settings, "supabase_service_role_key", SERVICE_KEY)
    storage = get_storage()
    assert isinstance(storage, SupabaseStorage)
    assert storage.bucket == settings.snapshot_bucket


def test_get_storage_supabase_needs_credentials(monkeypatch):
    monkeypatch.setattr(settings, "storage_backend", "supabase")
    monkeypatch.setattr(settings, "supabase_url", None)
    with pytest.raises(RuntimeError, match="SUPABASE_URL"):
        get_storage()
