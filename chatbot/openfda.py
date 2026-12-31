"""
openfda.py
OpenFDA drug-label client and label selection.

Kept apart from ingest_drugs.py so that looking up one label needs only `requests`,
not the LangChain/ChromaDB packages that building the knowledge base needs.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

import config
import requests
from errors import OpenFDAError

RX_PRODUCT_TYPE = "HUMAN PRESCRIPTION DRUG"
OTC_PRODUCT_TYPE = "HUMAN OTC DRUG"
RETRYABLE_STATUS = {429, 500, 502, 503, 504}


# =========================================================================== OpenFDA client


class OpenFDAClient:
    """Small OpenFDA drug-label client with retries and clear error reporting."""

    def __init__(
        self,
        session: requests.Session | None = None,
        api_key: str | None = config.OPENFDA_API_KEY,
        timeout: float = config.OPENFDA_TIMEOUT_SECONDS,
        max_retries: int = config.OPENFDA_MAX_RETRIES,
        backoff_seconds: float = 1.0,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.session = session or requests.Session()
        self.api_key = api_key
        self.timeout = timeout
        self.max_retries = max_retries
        self.backoff_seconds = backoff_seconds
        self.sleep = sleep

    def search(self, query: str, limit: int = config.OPENFDA_CANDIDATE_LIMIT) -> list[dict]:
        """Run one label search. Returns [] when OpenFDA reports no matches (HTTP 404)."""
        params: dict[str, Any] = {"search": query, "limit": limit}
        if self.api_key:
            params["api_key"] = self.api_key

        last_problem = "unknown error"
        for attempt in range(1, self.max_retries + 1):
            try:
                resp = self.session.get(config.OPENFDA_URL, params=params, timeout=self.timeout)
            except requests.RequestException as exc:
                last_problem = f"network error: {exc.__class__.__name__}"
            else:
                if resp.status_code == 200:
                    try:
                        return resp.json().get("results", [])
                    except ValueError as exc:
                        raise OpenFDAError("OpenFDA returned invalid JSON.") from exc
                if resp.status_code == 404:  # OpenFDA's way of saying "no matches"
                    return []
                if resp.status_code not in RETRYABLE_STATUS:
                    raise OpenFDAError(
                        f"OpenFDA request failed with HTTP {resp.status_code}.",
                        fix="Check the search query or try again later.",
                    )
                last_problem = f"HTTP {resp.status_code}"
            if attempt < self.max_retries:
                self.sleep(self.backoff_seconds * 2 ** (attempt - 1))

        raise OpenFDAError(
            f"OpenFDA is unavailable after {self.max_retries} attempts ({last_problem}).",
            fix="Check your internet connection, or set OPENFDA_API_KEY if you are rate limited.",
        )

    def fetch_candidates(self, generic_name: str) -> list[dict]:
        """Prescription labels first, then any label, for a generic drug name."""
        name_query = f'openfda.generic_name:"{generic_name}"'
        rx = self.search(f'{name_query} AND openfda.product_type:"{RX_PRODUCT_TYPE}"')
        anything = self.search(name_query)
        seen, merged = set(), []
        for label in rx + anything:
            key = label.get("set_id") or label.get("id") or id(label)
            if key not in seen:
                seen.add(key)
                merged.append(label)
        return merged


# =========================================================================== label selection


def _generic_names(label: dict) -> list[str]:
    return [n.lower() for n in label.get("openfda", {}).get("generic_name", [])]


def is_single_ingredient(label: dict, generic_name: str) -> bool:
    names = _generic_names(label)
    if len(names) != 1:
        return False
    name = names[0]
    return generic_name.lower() in name and not any(s in name for s in (" and ", ",", "/", ";"))


def is_prescription(label: dict) -> bool:
    return RX_PRODUCT_TYPE in label.get("openfda", {}).get("product_type", [])


def core_sections_present(label: dict) -> list[str]:
    """Which of the six core sections the label actually contains."""
    present = []
    for fld in config.CORE_SECTION_FIELDS:
        if fld == "warnings":
            if label.get("warnings") or label.get("warnings_and_cautions") or label.get("boxed_warning"):
                present.append(fld)
        elif label.get(fld):
            present.append(fld)
    return present


def select_best_label(candidates: list[dict], generic_name: str) -> dict | None:
    """Pick the most useful label for the drug.

    Ranking: names the drug > single ingredient > prescription > more core
    sections > most recent. Combination products are used only as a last resort.
    """
    matching = [c for c in candidates if any(generic_name.lower() in n for n in _generic_names(c))]
    if not matching:
        return None

    def rank(label: dict) -> tuple:
        return (
            is_single_ingredient(label, generic_name),
            is_prescription(label),
            len(core_sections_present(label)),
            label.get("effective_time", ""),
        )

    return max(matching, key=rank)
