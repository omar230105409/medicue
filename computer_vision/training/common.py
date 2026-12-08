"""Shared helpers for the training scripts (Colab/Kaggle only, never imported by the runtime or CI)."""

import json
import os
from pathlib import Path
from typing import Any

import yaml

TRAINING_DIR = Path(__file__).resolve().parent
SOURCES_FILE = TRAINING_DIR / "sources.yaml"
# Data and runs live outside the git checkout. Override with --work or MEDICUE_CV_WORK.
DEFAULT_WORK = Path(os.environ.get("MEDICUE_CV_WORK", Path.home() / "medicue-cv"))
CLASSES = ("full_front", "empty_front", "full_back", "empty_back")  # same order as POCKET_CLASSES
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}


def load_sources(path: Path = SOURCES_FILE, only: list[str] | None = None) -> list[dict[str, Any]]:
    """The sources from sources.yaml that are switched on (or exactly the ones named in only)."""
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if tuple(data["classes"]) != CLASSES:
        raise SystemExit(f"sources.yaml classes must be {CLASSES}")
    sources = data["sources"]
    if only:
        unknown = set(only) - {s["name"] for s in sources}
        if unknown:
            raise SystemExit(f"unknown sources: {sorted(unknown)}")
        return [s for s in sources if s["name"] in only]
    return [s for s in sources if s.get("use", True)]


def write_manifest(folder: Path, manifest: dict[str, Any]) -> None:
    """source.json: tells merge.py the format and where each split's images and labels are."""
    (folder / "source.json").write_text(json.dumps(manifest, indent=2, default=str), encoding="utf-8")


def read_manifest(folder: Path) -> dict[str, Any]:
    path = folder / "source.json"
    if not path.is_file():
        raise SystemExit(f"{path} is missing: run download.py for this source first")
    return json.loads(path.read_text(encoding="utf-8"))
