from typing import Literal

from pydantic import BaseModel, Field

# FCM registration tokens are URL-safe: letters, digits, '_', '-', ':' (and '.' on some platforms).
TOKEN_PATTERN = r"^[A-Za-z0-9_:\-.]{20,4096}$"


class PushTokenIn(BaseModel):
    token: str = Field(
        pattern=TOKEN_PATTERN,
        description="The phone's FCM registration token (FirebaseMessaging.instance.getToken()). "
        "Send it after every login and whenever onTokenRefresh fires.",
    )
    platform: Literal["android", "ios", "web"]


class PushTestOut(BaseModel):
    phones: int = Field(description="Phones registered to this account.")
    sent: int = Field(description="Phones Firebase accepted the test push for.")
    removed: int = Field(description="Phones Firebase no longer knows; they were removed.")
    failed: int = Field(description="Phones Firebase refused or could not reach right now.")
