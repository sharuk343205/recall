"""Models for the voice tutor."""
from pydantic import BaseModel


class MistakeCheck(BaseModel):
    wrong: bool
    quote: str
    correction: str


class CallMixup(BaseModel):
    said: str
    correction: str
    known_index: int | None


class CallMemory(BaseModel):
    summary: str
    next_step: str
    mixups: list[CallMixup]
    fixed: list[int]
