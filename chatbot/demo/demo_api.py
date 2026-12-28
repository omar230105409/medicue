"""Local FastAPI demonstration; fictional profiles only, never production."""

from functools import lru_cache

from backend_api import serialize_response
from medical_assistant import MediAssistant
from patient_database import load_session


@lru_cache(maxsize=1)
def _demo_assistant():
    session = load_session()
    if not session.is_sample_data:
        raise RuntimeError("The unauthenticated demo requires fictional sample data.")
    return MediAssistant(patient_session=session)


def create_demo_app():
    """Run locally: uvicorn demo.demo_api:create_demo_app --factory --host 127.0.0.1 --port 8000"""
    import config
    from fastapi import FastAPI
    from pydantic import BaseModel, ConfigDict, Field

    app = FastAPI(
        title="MediAssist local sample API", description="Educational demo. Fictional patient only."
    )

    class ChatRequest(BaseModel):
        model_config = ConfigDict(extra="forbid")
        question: str = Field(min_length=1, max_length=config.MAX_QUESTION_CHARS)

    # Local class annotations are resolved by FastAPI at registration time.
    @app.get("/health")
    def health():
        return {"status": "ok", "mode": "fictional_demo"}

    def chat(request):
        return serialize_response(_demo_assistant().ask(request.question))

    chat.__annotations__["request"] = ChatRequest
    app.post("/chat")(chat)
    return app
