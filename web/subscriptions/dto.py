from pydantic import BaseModel, StrictBool, StrictInt


class FeedDTO(BaseModel):
    id: str
    title: str
    enabled: int
    checked: float
    error: str


class SubscriptionsDTO(BaseModel):
    sources: dict[str, str]
    feeds: list[FeedDTO]
    enabled: bool
    fixed: str
    focus: str
    next: str


class SubscribeDTO(BaseModel):
    source: str


class ChangeSubscriptionDTO(BaseModel):
    id: str
    enabled: StrictInt


class ScheduleDTO(BaseModel):
    enabled: StrictBool
    fixed: str
    focus: str


class DigestResultDTO(BaseModel):
    sent: bool
