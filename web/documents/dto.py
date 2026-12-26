from pydantic import BaseModel


class FileDTO(BaseModel):
    id: str
    cid: str
    name: str
    size: int
    kind: str
    family: str
    version: int
    source: str


class DocumentPreviewDTO(BaseModel):
    pages: int
    checked: int
    blank: list[int]
    errors: list[int]


class SheetPreviewDTO(BaseModel):
    names: list[str]
    rows: list[list[str]]
    height: int
    width: int
