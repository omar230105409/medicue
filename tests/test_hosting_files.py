"""The image and the hosting settings agree with the code (Docker itself is not needed here)."""

import re
import shlex
from pathlib import Path

import yaml
from fastapi.testclient import TestClient
from uvicorn.importer import import_from_string

from app import behind_proxy
from app.config import Settings

ROOT = Path(__file__).resolve().parent.parent
DOCKERFILE = (ROOT / "Dockerfile").read_text(encoding="utf-8")
GUIDE = (ROOT / "docs" / "DEPLOY.md").read_text(encoding="utf-8")
HEROKU = yaml.safe_load((ROOT / "heroku.yml").read_text(encoding="utf-8"))
COMPOSE = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
OUTSIDE_THE_APP = {"api_base_url"}  # the phone app's


def test_every_folder_the_image_copies_exists():
    copied = re.findall(r"^COPY (?:--\S+ )?(\S+)/ \S+/$", DOCKERFILE, flags=re.MULTILINE)
    assert {"app", "alembic", "db", "scripts", "computer_vision", "chatbot"} <= set(copied)
    assert all((ROOT / folder).is_dir() for folder in copied)


def test_starting_the_image_does_not_change_the_database():
    start = DOCKERFILE[DOCKERFILE.index("\nCMD") :]
    assert "uvicorn" in start and "${PORT:-8000}" in start
    assert "alembic" not in start and "migrate" not in start


def test_heroku_runs_everything_from_the_one_image():
    assert HEROKU["build"] == {"docker": {"web": "Dockerfile"}}
    assert HEROKU["release"] == {"image": "web", "command": ["python -m scripts.migrate"]}
    assert set(HEROKU["run"]) == {"web", "worker"}
    assert HEROKU["run"]["worker"] == {"image": "web", "command": ["python -m app.worker"]}


def test_heroku_serves_the_app_that_reads_herokus_header():
    program, target, *options = HEROKU["run"]["web"].split()
    assert program == "uvicorn" and options == ["--host", "0.0.0.0", "--port", "$PORT"]
    assert import_from_string(target) is behind_proxy.heroku


def test_the_camera_switches_reach_the_docker_compose_containers():
    """The containers see only the settings listed there, so a missing one can't be changed in .env."""
    for service in ("api", "worker"):
        environment = COMPOSE["services"][service]["environment"]
        assert environment["CAMERA_MODE"] == "${CAMERA_MODE:-shadow}"
        assert environment["CAMERA_STRIP_REMINDER"] == "${CAMERA_STRIP_REMINDER:-true}"


def railway_settings() -> dict[str, list[str]]:
    """The table of the guide that people copy into Railway: name -> [value for web, value for worker]."""
    table = GUIDE[GUIDE.index("| Setting | `web` | `worker` |") :].split("\n\n")[0]
    rows = [
        [cell.strip().strip("`") for cell in line.strip(" |").split("|")] for line in table.splitlines()[2:]
    ]
    return {name: values for name, *values in rows}


def test_railway_starts_the_app_that_reads_railways_header():
    web, worker = railway_settings()["Custom start command"]
    # Railway doesn't fill in $PORT without a shell.
    shell, option, command = shlex.split(web)
    assert (shell, option) == ("sh", "-c")
    run, program, target, *options = command.split()
    assert (run, program) == ("exec", "uvicorn") and options == ["--host", "0.0.0.0", "--port", "$PORT"]
    assert import_from_string(target) is behind_proxy.railway
    assert worker == HEROKU["run"]["worker"]["command"][0]


def test_railway_updates_the_database_and_checks_a_real_page():
    settings = railway_settings()
    assert settings["Pre-deploy command"] == [HEROKU["release"]["command"][0], "empty"]
    path, _ = settings["Healthcheck path"]
    assert TestClient(behind_proxy.railway).get(path).json() == {"status": "ok"}


def test_the_guide_names_real_settings_and_shows_no_secret():
    """Every NAME=value the guide tells people to type exists in the app, and secrets have no value there."""
    typed = dict(re.findall(r"\b([A-Z][A-Z_]{3,})=([^\s`]+)", GUIDE))
    names = {name.lower() for name in typed} - OUTSIDE_THE_APP
    assert names <= set(Settings.model_fields)
    assert typed["CAMERA_MODE"] == "shadow" and typed["STORAGE_BACKEND"] == "supabase"
    assert (ROOT / typed["VISION_MODEL_PATH"]).is_file()
    secret = re.compile("SECRET|KEY|DATABASE_URL|JSON")
    assert not [name for name in typed if secret.search(name)]
