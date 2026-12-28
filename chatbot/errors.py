"""
errors.py
Application-level exceptions.

Each error carries a short, user-friendly message and an optional "fix" hint
(usually a terminal command) so the CLI and Streamlit UI can show something
understandable instead of a raw traceback.
"""

from __future__ import annotations


class MediAssistError(Exception):
    """Base class for all expected, user-facing errors."""

    def __init__(self, message: str, fix: str | None = None):
        super().__init__(message)
        self.message = message
        self.fix = fix

    def __str__(self) -> str:
        return f"{self.message} (Fix: {self.fix})" if self.fix else self.message


class OllamaConnectionError(MediAssistError):
    """The Ollama server cannot be reached."""


class ModelNotFoundError(MediAssistError):
    """A required Ollama model has not been pulled."""


class EmptyKnowledgeBaseError(MediAssistError):
    """The Chroma medical knowledge base is missing or has no documents."""


class OpenFDAError(MediAssistError):
    """The OpenFDA API returned an error or could not be reached."""


class IngestionError(MediAssistError):
    """Building the knowledge base failed; the existing database was kept."""


class InvalidQuestionError(MediAssistError):
    """The user's input is empty, too long, or otherwise unusable."""


class PatientDataError(MediAssistError):
    """The patient data file is missing, invalid, or the profile does not exist."""
