"""POST /auth/google: Google ID tokens are checked for real, signed here with a test RSA key."""

import time
from types import SimpleNamespace

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.config import settings
from app.models import PushToken, User, UserSettings
from app.services import google_auth_service
from tests.conftest import PASSWORD

GOOGLE = "/api/v1/auth/google"
LOGIN = "/api/v1/auth/login"
REFRESH = "/api/v1/auth/refresh"
CLIENT_ID = "web-client.apps.googleusercontent.com"
SUB = "109876543210987654321"

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


class FakeJwks:
    """Stands in for Google's key endpoint: always returns the test public key."""

    def __init__(self, error: Exception | None = None):
        self.error = error

    def get_signing_key_from_jwt(self, token: str):
        if self.error:
            raise self.error
        jwt.get_unverified_header(token)  # a malformed token fails here, like with the real client
        return SimpleNamespace(key=KEY.public_key())


@pytest.fixture(autouse=True)
def google_setup(monkeypatch):
    monkeypatch.setattr(settings, "google_client_ids", f" {CLIENT_ID} , other.apps.googleusercontent.com")
    monkeypatch.setattr(google_auth_service, "_jwks_client", FakeJwks())


def google_token(key=KEY, **overrides) -> str:
    now = int(time.time())
    claims = {
        "iss": "https://accounts.google.com",
        "aud": CLIENT_ID,
        "sub": SUB,
        "email": "Rana.Ali@gmail.com",
        "email_verified": True,
        "name": "Rana Ali",
        "iat": now,
        "exp": now + 3600,
    }
    claims.update(overrides)
    claims = {k: v for k, v in claims.items() if v is not None}
    return jwt.encode(claims, key, algorithm="RS256", headers={"kid": "test"})


def sign_in(client, token=None, **body):
    return client.post(GOOGLE, json={"id_token": token or google_token(), **body})


def test_new_google_user_is_asked_for_role_and_consent(client, db):
    response = sign_in(client)
    assert response.status_code == 400
    assert response.json()["code"] == "GOOGLE_SIGNUP_REQUIRED"
    assert db.scalar(select(User).where(User.email == "rana.ali@gmail.com")) is None


def test_new_account_needs_consent(client, db):
    response = sign_in(client, role=1, consent=False)
    assert response.status_code == 400
    assert response.json()["code"] == "CONSENT_REQUIRED"
    assert db.scalar(select(User).where(User.email == "rana.ali@gmail.com")) is None


def test_new_google_user_gets_an_account_and_tokens(client, db):
    response = sign_in(client, role=2, consent=True, timezone="Africa/Cairo")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["access_token"] and body["refresh_token"] and body["token_type"] == "bearer"

    user = db.scalar(select(User).where(User.email == "rana.ali@gmail.com"))
    assert user.google_sub == SUB
    assert user.full_name == "Rana Ali"
    assert user.role == 2
    assert user.timezone == "Africa/Cairo"
    assert user.consent_accepted_at is not None
    assert db.scalar(select(UserSettings).where(UserSettings.user_id == user.id)) is not None

    me = client.get("/api/v1/users/me", headers={"Authorization": f"Bearer {body['access_token']}"})
    assert me.status_code == 200 and me.json()["email"] == "rana.ali@gmail.com"


def test_a_google_account_has_no_usable_password(client, db):
    sign_in(client, role=1, consent=True)
    for guess in ("", PASSWORD, SUB):
        assert client.post(LOGIN, json={"email": "rana.ali@gmail.com", "password": guess}).status_code in (
            401,
            422,
        )


def test_name_falls_back_to_the_email_and_is_cut_to_fit(client, db):
    sign_in(client, google_token(name=None), role=1, consent=True)
    assert db.scalar(select(User.full_name).where(User.google_sub == SUB)) == "rana.ali"

    sign_in(client, google_token(sub="2", email="long@gmail.com", name="x" * 300), role=1, consent=True)
    assert len(db.scalar(select(User.full_name).where(User.google_sub == "2"))) == 120


def test_signing_in_again_finds_the_account_by_google_id(client, db):
    sign_in(client, role=1, consent=True)
    # The Google account's email changed; it is still the same account.
    response = sign_in(client, google_token(email="new.address@gmail.com"))
    assert response.status_code == 200
    assert db.scalars(select(User).where(User.google_sub == SUB)).one().email == "rana.ali@gmail.com"


def test_an_existing_password_account_asks_for_its_password_first(client, db, user):
    response = sign_in(client, google_token(email="PATIENT@example.com"))

    assert response.status_code == 409
    assert response.json()["code"] == "GOOGLE_LINK_NEEDS_PASSWORD"
    db.refresh(user)
    assert user.google_sub is None


def test_the_right_password_links_the_account(client, db, user):
    response = sign_in(client, google_token(email="PATIENT@example.com"), password=PASSWORD)

    assert response.status_code == 200, response.text
    db.refresh(user)
    assert user.google_sub == SUB
    # Linking changes nothing else: the password still works, and Google alone signs in from now on.
    assert client.post(LOGIN, json={"email": user.email, "password": PASSWORD}).status_code == 200
    assert sign_in(client, google_token(email=user.email)).status_code == 200


def test_a_wrong_password_does_not_link(client, db, user):
    # Someone else registered this address first; the real owner signing in with Google can't take it
    # over (with the other person's caregivers and bottles) without that person's password.
    response = sign_in(client, google_token(email=user.email), password="not-the-password")

    assert response.status_code == 401
    assert response.json()["code"] == "BAD_CREDENTIALS"
    db.refresh(user)
    assert user.google_sub is None


def test_linking_keeps_the_existing_sessions(client, db, user):
    refresh = client.post(LOGIN, json={"email": user.email, "password": PASSWORD}).json()["refresh_token"]
    db.add(PushToken(user_id=user.id, token="my-phone", platform="android"))
    db.commit()

    assert sign_in(client, google_token(email=user.email), password=PASSWORD).status_code == 200

    assert client.post(REFRESH, json={"refresh_token": refresh}).status_code == 200
    assert len(db.scalars(select(PushToken).where(PushToken.user_id == user.id)).all()) == 1


def test_email_linked_to_another_google_account_is_refused(client, db, user):
    user.google_sub = "someone-else"
    db.commit()
    response = sign_in(client, google_token(email=user.email))
    assert response.status_code == 409
    assert response.json()["code"] == "GOOGLE_ACCOUNT_MISMATCH"


@pytest.mark.parametrize(
    "token",
    [
        pytest.param(lambda: google_token(aud="someone-elses-client"), id="wrong audience"),
        pytest.param(lambda: google_token(iss="https://evil.example.com"), id="wrong issuer"),
        pytest.param(lambda: google_token(exp=int(time.time()) - 3600), id="expired"),
        pytest.param(lambda: google_token(key=OTHER_KEY), id="not signed by Google"),
        pytest.param(lambda: google_token(sub=None), id="no subject"),
        pytest.param(lambda: "not-a-jwt", id="garbage"),
        pytest.param(
            lambda: jwt.encode({"sub": SUB, "aud": CLIENT_ID}, "secret", algorithm="HS256"), id="HS256 trick"
        ),
    ],
)
def test_bad_tokens_are_rejected(client, db, token):
    response = sign_in(client, token(), role=1, consent=True)
    assert response.status_code == 401
    assert response.json()["code"] == "INVALID_GOOGLE_TOKEN"
    assert db.scalar(select(User).where(User.email == "rana.ali@gmail.com")) is None


def test_second_listed_client_id_is_accepted(client):
    assert (
        sign_in(
            client, google_token(aud="other.apps.googleusercontent.com"), role=1, consent=True
        ).status_code
        == 200
    )


@pytest.mark.parametrize("verified", [False, "false", None])
def test_unverified_email_is_refused(client, verified):
    response = sign_in(client, google_token(email_verified=verified), role=1, consent=True)
    assert response.status_code == 401
    assert response.json()["code"] == "GOOGLE_EMAIL_UNVERIFIED"


def test_old_string_true_counts_as_verified(client):
    assert sign_in(client, google_token(email_verified="true"), role=1, consent=True).status_code == 200


def test_turned_off_without_client_ids(client, monkeypatch):
    monkeypatch.setattr(settings, "google_client_ids", " ")
    response = sign_in(client, role=1, consent=True)
    assert response.status_code == 503
    assert response.json()["code"] == "GOOGLE_SIGN_IN_DISABLED"


def test_google_unreachable_is_a_503(client, monkeypatch):
    monkeypatch.setattr(google_auth_service, "_jwks_client", FakeJwks(jwt.PyJWKClientConnectionError("down")))
    response = sign_in(client, role=1, consent=True)
    assert response.status_code == 503
    assert response.json()["code"] == "GOOGLE_UNAVAILABLE"


def test_unknown_key_id_is_a_bad_token(client, monkeypatch):
    monkeypatch.setattr(google_auth_service, "_jwks_client", FakeJwks(jwt.PyJWKClientError("no key")))
    assert sign_in(client, role=1, consent=True).json()["code"] == "INVALID_GOOGLE_TOKEN"


def test_request_validation(client):
    assert client.post(GOOGLE, json={}).status_code == 422
    assert client.post(GOOGLE, json={"id_token": ""}).status_code == 422
    assert client.post(GOOGLE, json={"id_token": "x" * 5000}).status_code == 422
    assert client.post(GOOGLE, json={"id_token": "x", "password": "p" * 129}).status_code == 422
    assert client.post(GOOGLE, json={"id_token": "x", "role": 0}).status_code == 422


def test_the_real_key_client_is_built_once(monkeypatch):
    monkeypatch.setattr(google_auth_service, "_jwks_client", None)
    first = google_auth_service._jwks()
    assert isinstance(first, jwt.PyJWKClient)
    assert google_auth_service._jwks() is first


def test_two_sign_ups_at_once_end_in_one_account(client, db, monkeypatch):
    real_create = google_auth_service._create

    def other_request_wins(db_, identity, data):
        real_create(db_, identity, data)  # the other request's insert lands first
        raise IntegrityError("INSERT INTO users", {}, Exception("duplicate key"))

    monkeypatch.setattr(google_auth_service, "_create", other_request_wins)
    assert sign_in(client, role=1, consent=True).status_code == 200
    assert len(db.scalars(select(User).where(User.google_sub == SUB)).all()) == 1


def test_an_insert_error_that_is_not_a_race_is_not_hidden(client, monkeypatch):
    def broken(db_, identity, data):
        raise IntegrityError("INSERT INTO users", {}, Exception("something else"))

    monkeypatch.setattr(google_auth_service, "_create", broken)
    with pytest.raises(IntegrityError):
        sign_in(client, role=1, consent=True)
