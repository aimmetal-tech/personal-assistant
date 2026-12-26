from pydantic import BaseModel, ConfigDict, StrictBool


class InspectorDTO(BaseModel):
    enabled: StrictBool


class TraceGroupDTO(BaseModel):
    id: int
    source: str
    cid: str
    created: float
    events: int


class TraceEventDTO(BaseModel):
    model_config = ConfigDict(extra="allow")
    created: float
