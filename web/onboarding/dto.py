from pydantic import BaseModel, StrictBool, StrictInt


class ProfileFieldsDTO(BaseModel):
    assistantName: str
    userName: str
    background: str
    goals: str
    communicationStyle: str


class ProfileDTO(BaseModel):
    subscriptions: bool
    instance: str
    fields: ProfileFieldsDTO
    step: int
    tested: bool
    embeddingTested: bool
    embeddingConfirmed: bool
    greeting: bool
    completed: bool


class ProfileUpdateDTO(BaseModel):
    fields: ProfileFieldsDTO
    step: StrictInt
    guided: StrictBool = False


class GreetingDTO(BaseModel):
    skip: StrictBool = False


class CompleteDTO(BaseModel):
    daily: StrictBool = False
