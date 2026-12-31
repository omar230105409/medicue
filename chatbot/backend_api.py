"""Integration boundary. The backend resolves the authenticated patient.

No production authentication/database implementation is fabricated here.
The local demo implementation lives in demo/demo_api.py.
"""

from __future__ import annotations

from dataclasses import asdict

from medical_assistant import MediAssistant
from patient_database import PatientSession
from rag_pipeline import RAGPipeline


def serialize_response(response):
    return {
        "answer": response.preview or response.answer,
        "details": response.answer,
        "route": response.route,
        "mode": response.mode,
        "status": response.status,
        "sources": [asdict(s) for s in response.sources],
        "used_patient_db": response.used_patient_db,
        "used_knowledge_base": response.used_knowledge_base,
        "fix": response.fix,
    }


def answer_for_session(question: str, *, session: PatientSession, rag: RAGPipeline | None = None):
    """Invoke only after backend auth/ownership validation; never trust a raw patient ID.

    A session must contain the authenticated user's current prescription data.
    Only the shared drug-label pipeline may be reused across users, never the
    MediAssistant or PatientSession instance.
    """
    if not isinstance(session, PatientSession):
        raise TypeError("An authenticated PatientSession must be supplied by the backend.")
    return serialize_response(MediAssistant(patient_session=session, rag=rag).ask(question))


def create_demo_app():
    """Compatibility entry point for the old local-demo command."""
    from demo.demo_api import create_demo_app as factory

    return factory()
