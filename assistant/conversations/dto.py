"""Immutable commit input; no live graph state or session escapes into storage."""

from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict


class CachedMessage(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    id: int
    source: str
    position: int
    role: Literal["human", "ai", "tool"]
    content: str
    meta: str


class CachedGroup(BaseModel):
    """Only the immutable inputs to timeline presentation, bound to one Redis key."""

    model_config = ConfigDict(strict=True, extra="forbid")
    key: str
    seq: int
    source: str
    updated: float
    day: str
    request: str
    reply: str | None
    presentation: str
    attachments: str
    messages: list[CachedMessage]


@dataclass(frozen=True, slots=True)
class HistoryWindow:
    through: int
    checkpoints: int | None
    privacy: int | None
    rows: list[dict]
    groups: dict[str, list[dict]]
    omitted: set[str]


@dataclass(frozen=True, slots=True)
class CompletedTurnDTO:
    source: str
    reply: str
    revision: int
    summary: str
    through_seq: int
    active: str
    dependencies: set[str]
    advice: dict[str, str]
    boundary: int
    query: tuple[str, bytes] | None
    objects: dict[str, str]
