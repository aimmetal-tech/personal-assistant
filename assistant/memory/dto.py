"""Memory extraction and erasure payloads. No database identity or connection state."""

from dataclasses import dataclass
from typing import Literal

from pydantic import AwareDatetime, BaseModel, Field, model_validator


class Fact(BaseModel):
    action: Literal["add", "forget"]
    key: str = Field(min_length=1)
    scope: str
    value: str
    evidence: str
    labels: list[str]
    lifetime: Literal["persistent", "temporary", "bounded"] = "persistent"
    valid_until: AwareDatetime | None = None

    @model_validator(mode="after")
    def check_expiry(self):
        if (self.lifetime == "bounded") != (self.valid_until is not None):
            raise ValueError("有期限的信息必须提供带时区的截止时间")
        return self


class ExtractedFact(Fact):
    lifetime: Literal["persistent", "temporary", "bounded"]


class Extraction(BaseModel):
    facts: list[ExtractedFact]
    clarify: str
    task_only: bool = False
    history_refs: list[int] = Field(default_factory=list)
    source_until: AwareDatetime | None = None


class LeakDecision(BaseModel):
    id: str = Field(min_length=1)
    leaks: bool = Field(strict=True)


class LeakBatch(BaseModel):
    decisions: list[LeakDecision]


@dataclass(frozen=True)
class ForgottenFact:
    key: str
    scope: str
    value: str
    labels: tuple[str, ...]
    fact_id: int = 0
    source: str = ""


@dataclass(frozen=True)
class ScanCandidate:
    cid: str
    source: str
    target_type: str
    target_id: str
    version: str
    text: str
    from_bm25: bool = False
    from_vector: bool = False


@dataclass(frozen=True)
class BackfillItem:
    id: int
    source: str
    text: str
    version: str
