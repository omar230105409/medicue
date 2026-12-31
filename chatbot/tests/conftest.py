"""
Shared pytest setup.

Test categories
---------------
* Offline (default, no marker): mocked HTTP, fake embeddings, fake LLM.
* @pytest.mark.ollama : needs a running Ollama with llama3.2 + nomic-embed-text.
* @pytest.mark.network: needs internet access to api.fda.gov.

Live tests are opt-in using --live and are skipped if the external service is unavailable.
Run only offline tests with:
    pytest -m "not ollama and not network"
"""

from __future__ import annotations

import sys
from functools import lru_cache
from pathlib import Path

import pytest
import requests

# Make the project root importable (tests live in ./tests).
PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

# Imported under another name: pytest hooks receive a parameter called `config`.
import config as app_config  # noqa: E402


@lru_cache(maxsize=1)
def _ollama_models() -> frozenset[str] | None:
    """Return the set of pulled Ollama model names, or None if Ollama is down."""
    try:
        resp = requests.get(f"{app_config.OLLAMA_BASE_URL}/api/tags", timeout=3)
        resp.raise_for_status()
        return frozenset(m["name"].split(":")[0] for m in resp.json().get("models", []))
    except (requests.RequestException, ValueError, KeyError):
        return None


@lru_cache(maxsize=1)
def _openfda_reachable() -> bool:
    try:
        return requests.get(app_config.OPENFDA_URL, params={"limit": 1}, timeout=10).ok
    except requests.RequestException:
        return False


def ollama_skip_reason() -> str | None:
    """Why Ollama-backed tests cannot run, or None if they can."""
    models = _ollama_models()
    required = {app_config.LLM_MODEL, app_config.EMBED_MODEL}
    if models is None:
        return "Ollama server is not reachable"
    if not required <= models:
        return f"Ollama models missing: {sorted(required - models)}"
    return None


def pytest_addoption(parser):
    parser.addoption(
        "--live",
        action="store_true",
        default=False,
        help="Allow tests requiring a real Ollama server or OpenFDA",
    )


def pytest_collection_modifyitems(config, items):
    live = config.getoption("--live")
    for item in items:
        if not ("ollama" in item.keywords or "network" in item.keywords):
            continue
        if not live:
            item.add_marker(pytest.mark.skip(reason="Live services are opt-in: use --live"))
            continue
        if "ollama" in item.keywords:
            reason = ollama_skip_reason()
            if reason:
                item.add_marker(pytest.mark.skip(reason=reason))
        if "network" in item.keywords and not _openfda_reachable():
            item.add_marker(pytest.mark.skip(reason="OpenFDA API is not reachable"))
