from pydantic import BaseModel, Field


class UserDTO(BaseModel):
    email: str
    enabled: bool
    uid: str


class AuthConfigDTO(BaseModel):
    siteKey: str


class SendCodeDTO(BaseModel):
    email: str
    token: str = Field(repr=False)


class LoginDTO(BaseModel):
    email: str
    password: str = Field(repr=False)


class RegisterDTO(LoginDTO):
    code: str = Field(repr=False)


class SessionDTO(BaseModel):
    email: str


class SentDTO(BaseModel):
    sent: bool


class LoggedOutDTO(BaseModel):
    ok: bool
