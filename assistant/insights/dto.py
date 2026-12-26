from datetime import date

from pydantic import BaseModel, Field


class Citation(BaseModel):
    number: int = Field(strict=True, ge=1, le=10)
    quote: str = Field(min_length=2, max_length=160)


class Insight(BaseModel):
    conclusion: str = Field(min_length=2, max_length=240)
    evidence: list[Citation] = Field(min_length=2, max_length=10)
    inferred: bool
    valid_through: date | None = None


class Review(BaseModel):
    insights: list[Insight] = Field(max_length=4)
