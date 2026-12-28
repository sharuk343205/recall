"""Pydantic models for capture endpoints and LLM structured outputs."""
from pydantic import BaseModel, Field, field_validator
from typing import Literal
from models.common import ContentType, QuestionType, TechniqueType


# --- API Request/Response ---

SourceType = Literal[
    "text", "voice", "url", "reflection", "extension", "pdf", "youtube", "teach", "loci",
]


class CaptureRequest(BaseModel):
    raw_text: str = Field(..., min_length=1, max_length=200_000)
    source_type: SourceType = "text"
    why_it_matters: str | None = Field(default=None, max_length=1000)
    source_url: str | None = Field(default=None, max_length=2000)
    tags: list[str] = Field(default_factory=list, max_length=20)

    @field_validator("raw_text")
    @classmethod
    def _reject_blank(cls, v: str) -> str:
        # min_length alone passes "   \n\t  ", which then strips to empty and burns
        # an LLM call on nothing. Validate the stripped value instead.
        if not v.strip():
            raise ValueError("raw_text must contain non-whitespace characters")
        return v.replace("\x00", "")  # Postgres text cannot hold NUL


class URLCaptureRequest(BaseModel):
    url: str = Field(..., min_length=1, max_length=2000)
    why_it_matters: str | None = Field(default=None, max_length=1000)
    tags: list[str] = Field(default_factory=list, max_length=20)


class TagItem(BaseModel):
    id: str
    name: str
    count: int


class TagUpdateRequest(BaseModel):
    tags: list[str] = Field(default_factory=list, max_length=20)


class CaptureResponse(BaseModel):
    capture_id: str
    facts_count: int          # new facts stored
    questions_count: int
    duplicates_count: int = 0  # facts you already had
    replaced_count: int = 0    # older facts this capture corrected
    conflicts_count: int = 0   # facts that disagree with one you already had
    status: str  # "complete" | "no_facts" | "extraction_failed" | "questions_failed"
    processing_time_ms: int
    message: str | None = None


class CaptureListItem(BaseModel):
    id: str
    raw_text: str
    source_type: str
    facts_count: int
    created_at: str
    status: str = "complete"
    tags: list[str] = Field(default_factory=list)


class CaptureDetail(BaseModel):
    id: str
    raw_text: str
    source_type: str
    why_it_matters: str | None
    created_at: str
    source_url: str | None = None
    status: str = "complete"
    next_retry_at: str | None = None
    tags: list[str] = Field(default_factory=list)
    facts: list["FactItem"]
    questions: list["QuestionItem"]


class FactItem(BaseModel):
    id: str
    content: str
    content_type: str
    created_at: str
    also_seen: int = 0               # other captures that said the same thing
    from_other_capture: bool = False  # first learned elsewhere, repeated here
    replaced_by: str | None = None   # text of the fact that replaced this one


class QuestionItem(BaseModel):
    id: str
    question_text: str
    answer_text: str
    question_type: str
    technique_used: str | None
    mnemonic_hint: str | None
    state: int
    due: str


# --- LLM Structured Output Schemas ---

class Fact(BaseModel):
    content: str
    content_type: ContentType


class ExtractedFacts(BaseModel):
    topic: str
    facts: list[Fact]


class GeneratedQuestion(BaseModel):
    question_text: str
    answer_text: str
    question_type: QuestionType
    fact_index: int = 0
    technique: TechniqueType = "none"
    hint: str | None = None
    category: str | None = None


class GeneratedQuestions(BaseModel):
    questions: list[GeneratedQuestion]


class QuestionReview(BaseModel):
    index: int
    verdict: Literal["keep", "rewrite", "drop"]
    question_text: str | None = None
    answer_text: str | None = None
    hint_ok: bool = True


class QuestionReviews(BaseModel):
    reviews: list[QuestionReview]


class FactDecision(BaseModel):
    new_index: int
    action: Literal["new", "duplicate", "replaces", "conflict"]
    known_index: int | None = None
    reason: str = ""


class FactDecisions(BaseModel):
    decisions: list[FactDecision]


class TidyVerdict(BaseModel):
    relation: Literal["duplicate", "conflict", "different"]
    reason: str
