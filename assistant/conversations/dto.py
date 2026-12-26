"""Immutable commit input; no live graph state or session escapes into storage."""

from dataclasses import dataclass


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
