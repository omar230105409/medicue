"""The "Ask MediCue" chat of the app."""

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from app.core.deps import get_current_user
from app.core.rate_limit import CHAT_LIMIT, limiter, user_key
from app.database import get_db
from app.models import User
from app.schemas.chat import ChatAnswer, ChatQuestion
from app.services import chat_service

router = APIRouter(prefix="/chat", tags=["chat"])


@router.post(
    "",
    response_model=ChatAnswer,
    responses={
        429: {"description": "Too many questions."},
        503: {"description": "CHAT_UNAVAILABLE: turned off or not installed on this server."},
    },
)
@limiter.limit(CHAT_LIMIT, key_func=user_key)
def ask(
    data: ChatQuestion,
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Answer one question, in English or Arabic, from medicine labels or the patient's own record.
    It never advises changing a dose, and questions are not stored. Can take up to about 12 seconds."""
    return chat_service.answer(db, user, data.message)
