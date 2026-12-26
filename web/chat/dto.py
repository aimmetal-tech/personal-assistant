from pydantic import BaseModel, Field, StrictInt

from assistant.conversations.page import PageContext
from web.onboarding.dto import ProfileDTO


class ChatRequestDTO(BaseModel):
    request_id: str
    text: str
    conversation_id: str = "main"
    attachments: list[str] = Field(default_factory=list, max_length=5)
    page_context: PageContext | None = None
    naming: StrictInt | None = None
    thread: object = None


class ChatResponseDTO(BaseModel):
    reply: str
    seq: int
    profile: ProfileDTO | None = None
    forgotten: bool = False
    forget_pending: bool = False
