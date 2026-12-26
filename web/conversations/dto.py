from typing import Literal

from pydantic import BaseModel

from web.documents.dto import FileDTO


class ConversationDTO(BaseModel):
    id: str
    title: str
    pending: bool
    activity: str | None
    titling: bool


class ConversationIdDTO(BaseModel):
    id: str


class RenameDTO(BaseModel):
    title: str


class QuoteDTO(BaseModel):
    seq: int
    role: Literal["user", "assistant"]
    excerpt: str


class TurnDTO(BaseModel):
    seq: int
    request: str
    reply: str | None
    day: str
    status: str
    kind: Literal["chat", "greeting", "digest"]
    attachments: list[FileDTO]
    outputs: list[FileDTO]
    choices: list[str] | None = None
    quote: QuoteDTO | None = None
    pending_forget: bool = False
    trace_id: int | None = None


class HistoryDTO(BaseModel):
    turns: list[TurnDTO]
    next_before: int | None = None
    next_after: int | None = None
    pending: bool
    pending_forgets: int
