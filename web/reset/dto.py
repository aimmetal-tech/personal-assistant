from typing import Literal

from pydantic import BaseModel


class ConfirmResetDTO(BaseModel):
    confirm: Literal[True]
