import uuid
from datetime import UTC, datetime, timedelta

import jwt
import pytest

from app.config import settings
from app.core.security import (
    create_access_token,
    decode_access_token,
    generate_refresh_token,
    hash_password,
    hash_token,
    verify_password,
    verify_token_hash,
)
from app.exceptions import Unauthorized


def test_password_hash_roundtrip():
    hashed = hash_password("secret-123")
    assert hashed.startswith("$2")  # bcrypt
    assert verify_password("secret-123", hashed)
    assert not verify_password("wrong", hashed)


def test_verify_password_with_malformed_hash_is_false():
    assert verify_password("anything", "not-a-hash") is False


def test_access_token_roundtrip():
    user_id = uuid.uuid4()
    payload = decode_access_token(create_access_token(user_id, 2))
    assert payload["sub"] == str(user_id)
    assert payload["role"] == 2
    assert payload["type"] == "access"


def test_expired_access_token_rejected():
    token = create_access_token(uuid.uuid4(), 1, now=datetime.now(UTC) - timedelta(hours=1))
    with pytest.raises(Unauthorized) as exc:
        decode_access_token(token)
    assert exc.value.code == "TOKEN_EXPIRED"


@pytest.mark.parametrize(
    "token",
    [
        "garbage",
        jwt.encode({"sub": "x", "type": "access", "exp": 9999999999}, "other-secret", algorithm="HS256"),
        jwt.encode(
            {"sub": "x", "type": "refresh", "exp": 9999999999}, settings.jwt_secret, algorithm="HS256"
        ),
        jwt.encode({"sub": "x", "exp": 9999999999}, settings.jwt_secret, algorithm="HS256"),
    ],
    ids=["not-a-jwt", "wrong-signature", "wrong-type", "missing-type"],
)
def test_invalid_access_tokens_rejected(token):
    with pytest.raises(Unauthorized) as exc:
        decode_access_token(token)
    assert exc.value.code == "TOKEN_INVALID"


def test_refresh_tokens_are_random_and_hashable():
    a, b = generate_refresh_token(), generate_refresh_token()
    assert a != b and len(a) >= 60
    assert hash_token(a) != a
    assert verify_token_hash(a, hash_token(a))
    assert not verify_token_hash(b, hash_token(a))
