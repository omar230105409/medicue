from pathlib import Path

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

    jwt_secret: str
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 30
    refresh_token_expire_days: int = 14

    cors_origins: str = "*"
    rate_limit_enabled: bool = True

    # Transactional email (password reset codes) through Brevo. Without an API key nothing is
    # sent: the email, code included, is written to the log so local development still works.
    brevo_api_key: str | None = None
    email_from: str | None = None  # a sender address the team has verified in Brevo
    email_from_name: str = "MediCue"
    password_reset_code_minutes: int = 15
    password_reset_max_attempts: int = 5

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]


settings = Settings()
