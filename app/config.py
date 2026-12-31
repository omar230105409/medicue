from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    """All settings come from environment variables or the .env file in the project root."""

    model_config = SettingsConfigDict(env_file=BASE_DIR / ".env", env_file_encoding="utf-8", extra="ignore")

    app_name: str = "MediCue API"
    environment: str = "development"
    debug: bool = False

    database_url: str
    test_database_url: str | None = None
    # Connections per process (API and worker each have their own pool). Supabase's poolers limit how many
    # clients may connect at once, so keep these small; a request that can't get a connection within
    # DB_POOL_TIMEOUT seconds fails instead of hanging until the app gives up.
    db_pool_size: int = 5
    db_max_overflow: int = 5
    db_pool_timeout: int = 10
    db_connect_timeout: int = 10
    db_pool_recycle_seconds: int = 300  # reconnect before the pooler drops a long-idle connection

    jwt_secret: str
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 30
    refresh_token_expire_days: int = 14

    cors_origins: str = "*"
    rate_limit_enabled: bool = True

    # Bottle camera (migration 0006, docs/CAMERA_VISION_PLAN.md).
    # off: photo uploads are rejected (today's behaviour). shadow: photos are read and stored, but doses
    # still follow the drawer/lid rule. on: camera readings decide the doses.
    camera_mode: Literal["off", "shadow", "on"] = "off"
    vision_counter: Literal["opencv", "onnx"] = "opencv"
    vision_model_path: Path | None = None  # model.onnx from the ML team (computer_vision/README.md)
    camera_confidence_min: float = 0.80
    # Remind the patient to add a new strip when a photo shows an empty strip or one pill left.
    camera_strip_reminder: bool = True
    # No camera result this long after the drawer opened: the drawer rule decides instead.
    camera_result_timeout_minutes: int = 2
    # The drawer layout (computer_vision/runtime/layouts) that scripts.seed gives new bottles.
    default_hardware_version: str = "drawer-v2"
    snapshot_max_bytes: int = 250_000
    max_request_bytes: int = 1_000_000  # any request body; must stay above snapshot_max_bytes
    snapshot_retention_days: int = 7
    snapshot_signed_url_seconds: int = 300
    storage_backend: Literal["local", "supabase"] = "local"
    storage_local_dir: Path = BASE_DIR / "var" / "snapshots"
    supabase_url: str | None = None
    supabase_service_role_key: str | None = None  # server only, never sent to the app
    snapshot_bucket: str = "bottle-snapshots"

    # Transactional email (password reset codes) through Brevo. Without an API key nothing is
    # sent: the email, code included, is written to the log so local development still works.
    brevo_api_key: str | None = None
    email_from: str | None = None  # a sender address the team has verified in Brevo
    email_from_name: str = "MediCue"
    password_reset_code_minutes: int = 15
    password_reset_max_attempts: int = 5

    # Phone push through Firebase Cloud Messaging (docs/PUSH.md). "log" sends nothing and writes each push
    # to the log, so the flow works locally without a Firebase project. "fcm" needs a service account:
    # the JSON file Firebase gives you (path), or the same JSON in one environment variable.
    push_provider: Literal["log", "fcm"] = "log"
    fcm_service_account_file: Path | None = None
    fcm_service_account_json: str | None = None  # server only, never sent to the app
    # Notifications older than this when the job first sees them stay in the feed only (e.g. after the
    # worker was down for hours, nobody wants a burst of stale alerts).
    push_max_age_minutes: int = 60
    push_batch_size: int = 100
    push_run_seconds: int = 20  # one push run stops after this; the rest waits for the next run

    # The app's chat (POST /chat, chatbot/). Needs requirements-chat.txt; without it the chat answers 503.
    chat_enabled: bool = True

    # Sign in with Google (POST /auth/google). The OAuth client IDs whose ID tokens we accept, comma
    # separated: the "Web application" client the app passes as serverClientId. Empty turns it off.
    google_client_ids: str = ""

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @property
    def google_client_id_list(self) -> list[str]:
        return [client_id.strip() for client_id in self.google_client_ids.split(",") if client_id.strip()]


settings = Settings()
