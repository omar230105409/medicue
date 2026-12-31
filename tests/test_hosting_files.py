"""The image and the hosting settings agree with the code (Docker itself is not needed here)."""

import re
from pathlib import Path

from app.config import Settings

ROOT = Path(__file__).resolve().parent.parent
DOCKERFILE = (ROOT / "Dockerfile").read_text(encoding="utf-8")
RAILWAY = (ROOT / ".railway" / "railway.ts").read_text(encoding="utf-8")
# Read by the Dockerfile's start command, not by app/config.py.
SERVER_SETTINGS = {"APP_MODULE"}


def test_every_folder_the_image_copies_exists():
    copied = re.findall(r"^COPY (?:--\S+ )?(\S+)/ \S+/$", DOCKERFILE, flags=re.MULTILINE)
    assert {"app", "alembic", "db", "scripts", "computer_vision", "chatbot"} <= set(copied)
    assert all((ROOT / folder).is_dir() for folder in copied)


def test_starting_the_image_does_not_change_the_database():
    start = DOCKERFILE[DOCKERFILE.index("\nCMD") :]
    assert "uvicorn" in start and "${PORT:-8000}" in start
    assert "alembic" not in start and "migrate" not in start


def test_only_the_api_updates_the_schema():
    api, worker = RAILWAY.split('service("worker"')
    assert 'preDeploy: "python -m scripts.migrate"' in api
    assert "preDeploy" not in worker
    assert 'start: "python -m app.worker"' in worker


def test_railway_settings_exist_in_the_app_and_hold_no_secret():
    values = dict(re.findall(r"^\s+([A-Z][A-Z_]+): (.+?),(?: //.*)?$", RAILWAY, flags=re.MULTILINE))
    assert {name.lower() for name in values.keys() - SERVER_SETTINGS} <= set(Settings.model_fields)
    assert values["APP_MODULE"] == '"app.behind_proxy:app"'
    assert "${APP_MODULE:-app.main:app}" in DOCKERFILE
    assert values["CAMERA_MODE"] == '"shadow"'
    assert values["STORAGE_BACKEND"] == '"supabase"'
    secret = re.compile("SECRET|KEY|URL|JSON|IDS|EMAIL")
    assert all(value == "preserve()" for name, value in values.items() if secret.search(name))
    assert (ROOT / values["VISION_MODEL_PATH"].strip('"')).is_file()
