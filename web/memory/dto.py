from pydantic import BaseModel


class BackfillDomainDTO(BaseModel):
    total: int
    done: int
    ready: bool


class BackfillStatusDTO(BackfillDomainDTO):
    model: str = ""
    dim: int = 0
    pending: int
    domains: dict[str, BackfillDomainDTO]


class IndexStatusDTO(BaseModel):
    backfill: BackfillStatusDTO
    pendingForgets: int
