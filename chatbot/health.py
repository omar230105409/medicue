"""
health.py
Lightweight status checks: is Ollama running, and has the knowledge base been built?

This module deliberately imports no AI libraries (LangChain and ChromaDB take ~15 s to
import on a typical laptop), so the web UI can draw the dashboard and its status panel
immediately while the AI components load in the background.
"""

from __future__ import annotations

import json
from pathlib import Path

import requests

import config
from errors import OllamaConnectionError


def list_ollama_models(base_url: str = config.OLLAMA_BASE_URL, timeout: float = 5) -> set[str]:
    """Return the names of pulled models (without ':tag'). Raises OllamaConnectionError."""
    try:
        resp = requests.get(f"{base_url}/api/tags", timeout=timeout)
        resp.raise_for_status()
        return {m["name"].split(":")[0] for m in resp.json().get("models", [])}
    except (requests.RequestException, ValueError, KeyError) as exc:
        raise OllamaConnectionError(
            f"Cannot connect to Ollama at {base_url}.",
            fix="Start Ollama (open the Ollama app or run `ollama serve`).",
        ) from exc


def load_manifest(db_dir: Path | str = config.DB_DIR) -> dict | None:
    """Read the ingestion manifest written by ingest_drugs.py, or None if not built."""
    path = Path(db_dir) / config.MANIFEST_PATH.name
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
