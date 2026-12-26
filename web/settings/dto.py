from pydantic import BaseModel, Field, StrictBool

from web.memory.dto import BackfillStatusDTO
from web.onboarding.dto import ProfileDTO
from web.settings.providers import ProviderProtocol


class ServiceDTO(BaseModel):
    url: str
    keySet: bool
    saved: bool
    model: str
    urls: list[str] = Field(default_factory=list)
    site: bool = False
    siteAvailable: bool = False
    local: bool = False
    dim: int = 0
    tested: bool = False
    confirmed: bool = False
    protocol: str = ""
    backfill: BackfillStatusDTO | None = None


class SettingsDTO(BaseModel):
    LLM: ServiceDTO
    EMBEDDING: ServiceDTO
    RERANK: ServiceDTO


class ModelChangeDTO(BaseModel):
    provider: str | None = None
    url: str = ""
    model: str = ""
    key: str = Field(default="", repr=False)
    models: list[str] = Field(default_factory=list)
    protocol: str = ""
    reset: StrictBool = False
    local: StrictBool = False
    confirm: StrictBool = False
    enabled: StrictBool = False


class ProviderDTO(BaseModel):
    id: str
    name: str
    protocol: ProviderProtocol
    url: str
    models: list[str]


class ProviderInputDTO(BaseModel):
    id: str | None = None
    name: str
    protocol: ProviderProtocol = "openai-completions"
    url: str
    models: list[str] = Field(default_factory=list)
    key: str = Field(default="", repr=False)


class ProviderCatalogDTO(BaseModel):
    providers: list[ProviderDTO]
    bindings: dict[str, str]


class ProviderModelsDTO(BaseModel):
    models: list[str]


class IntegrationDTO(BaseModel):
    enabled: bool


class TavilyInputDTO(BaseModel):
    key: str = Field(default="", repr=False)
    enabled: StrictBool = True


class EmbeddingTestDTO(BaseModel):
    key: str = Field(default="", repr=False)
    confirm: StrictBool = False


class EmbeddingResultDTO(BaseModel):
    profile: ProfileDTO
    settings: SettingsDTO


class RerankResultDTO(BaseModel):
    ok: bool
    protocol: str
    scores: list[float]
