"""
label_store.py
Reads the stored FDA labels (medical_chroma_db) without ChromaDB.

The knowledge base is one SQLite file. The MediCue server only looks labels up by medicine name, so it
does not need ChromaDB, an embedding model or Ollama. The file is opened read-only and never changed.
"""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from functools import cached_property
from pathlib import Path

import config
from drug_catalog import DrugCatalog


class LabelStore:
    """What smart_answers needs from the RAG pipeline: `.catalog` and `.store.get(where={"drug": ...})`."""

    def __init__(self, folder: Path | str = config.DB_DIR):
        self.path = Path(folder) / "chroma.sqlite3"

    @property
    def store(self) -> LabelStore:
        return self

    def _rows(self, sql: str, values: tuple = ()) -> list[dict]:
        entries: dict[int, dict] = defaultdict(dict)
        db = sqlite3.connect(f"{self.path.resolve().as_uri()}?mode=ro&immutable=1", uri=True)
        try:
            for row, key, text, number in db.execute(sql, values):
                entries[row][key] = number if text is None else text
        finally:
            db.close()
        return list(entries.values())

    @cached_property
    def catalog(self) -> DrugCatalog:
        return DrugCatalog.from_metadatas(
            self._rows(
                "SELECT id, key, string_value, int_value FROM embedding_metadata "
                "WHERE key != 'chroma:document' ORDER BY id"
            )
        )

    def get(self, where: dict[str, str], include: list[str] | None = None) -> dict[str, list]:
        rows = self._rows(
            "SELECT id, key, string_value, int_value FROM embedding_metadata WHERE id IN "
            "(SELECT id FROM embedding_metadata WHERE key = 'drug' AND string_value = ?) ORDER BY id",
            (where["drug"],),
        )
        return {"documents": [r.pop("chroma:document", None) for r in rows], "metadatas": rows}
