"""The app's "Ask MediCue" chat."""

from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints

ChatKind = Literal["emergency", "refusal", "own_data", "medicine_info", "help", "unknown"]


class ChatQuestion(BaseModel):
    message: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)] = Field(
        examples=["When is my next dose?"]
    )


class ChatSource(BaseModel):
    title: str
    url: str | None = None


class ChatAnswer(BaseModel):
    kind: ChatKind = Field(
        description="emergency: get help now. refusal: a question for a doctor or pharmacist (changing, "
        "stopping or missing a dose). own_data: from the patient's own record. medicine_info: from the "
        "medicine's label. help: how to use MediCue. unknown: no answer found."
    )
    language: Literal["en", "ar"]
    answer: str
    sources: list[ChatSource] = Field(default_factory=list)
    emergency_number: str | None = Field(None, description="Set for an emergency, to offer a call button.")
