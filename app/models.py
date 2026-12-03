from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class LoadProbeStart(BaseModel):
    kind: Literal["latency", "throughput"]
    requests_per_minute: int = Field(default=20, ge=1)
    in_flight: int = Field(default=8, ge=1)
    duration_seconds: int | None = Field(default=None, ge=1, le=172800)
    runner: Literal["api", "durable"] = "api"
    marketplace: Literal["ae", "com", "mixed"] = "ae"


class Money(BaseModel):
    amount: str | None = None
    currency: str = "AED"
    list_amount: str | None = None
    discount_amount: str | None = None
    discount_percent: float | None = None


class Rating(BaseModel):
    value: float | None = None
    count: int | None = None


class ShippingCost(BaseModel):
    amount: str | None = None
    currency: str = "AED"


class ShippingOption(BaseModel):
    method: str | None = None
    price_text: str | None = None
    free: bool | None = None
    cost: ShippingCost | None = None
    delivery_time: str | None = None
    program: str | None = None


class ShippingInfo(BaseModel):
    delivery_location: str | None = None
    free: bool | None = None
    cost: ShippingCost | None = None
    delivery_time: str | None = None
    method: str | None = None
    prime_eligible: bool | None = None
    prime_delivery_time: str | None = None
    options: list[ShippingOption] = Field(default_factory=list)


class SelectedVariant(BaseModel):
    asin: str
    title: str | None = None
    url: str
    price: Money | None = None
    shipping: ShippingInfo | None = None
    availability: str = "unknown"
    rating: Rating = Field(default_factory=Rating)
    images: list[str] = Field(default_factory=list)
    seller: str | None = None
    fulfilled_by: str | None = None
    attributes: dict[str, str] = Field(default_factory=dict)


class VariantOption(BaseModel):
    asin: str
    attributes: dict[str, str] = Field(default_factory=dict)
    swatch_image_url: str | None = None
    price: Money | None = None
    image: str | None = None
    availability: str | None = None
    selected: bool = False


class VariantDimensionValue(BaseModel):
    value: str
    asin: str | None = None
    selected: bool = False


class VariantDimension(BaseModel):
    key: str
    label: str
    values: list[VariantDimensionValue] = Field(default_factory=list)


class ProductResponse(BaseModel):
    model_config = ConfigDict(extra="ignore")

    requested_asin: str
    parent_asin: str
    marketplace: str
    url: str
    selected: SelectedVariant
    variant_dimensions: list[VariantDimension] = Field(default_factory=list)
    variant_options: list[VariantOption] = Field(default_factory=list)
    variant_options_complete: bool = True
    enrichment: str = "none"
    fetched_at: str
    cache_hit: bool = False
    latency_ms: int | None = None


class ResolveRequest(BaseModel):
    url: str = Field(min_length=8, max_length=2048)
    wait_ms: int | None = Field(default=None, ge=0, le=55000)
    refresh: bool = False
    enrich_variants: bool = False


class ImportRequest(BaseModel):
    urls: list[str] = Field(min_length=1, max_length=50)
    refresh: bool = False


class JobView(BaseModel):
    job_id: str
    status: str
    url: str
    created_at: str
    started_at: str | None = None
    finished_at: str | None = None
    result: ProductResponse | None = None
    error: dict[str, Any] | None = None
    attempts: int = 0
    max_attempts: int = 3
    next_attempt_at: str | None = None


class ImportJob(BaseModel):
    job_id: str
    status: str
    url: str
    asin: str


class ImportResponse(BaseModel):
    jobs: list[ImportJob]


class EgressStatus(BaseModel):
    name: str
    geo: str
    enabled: bool
    available: bool
    proxy_configured: bool
    proxy_display: str | None = None
    exit_key: str | None = None
    exit_ip: str | None = None
    exit_retired: bool = False
    cooldown_remaining_seconds: int = 0
    requests_today: int = 0
    daily_budget: int = 0
    successes: int = 0
    blocks: int = 0
    last_latency_ms: int | None = None
    last_status: int | None = None
    last_error: str | None = None


class EgressListResponse(BaseModel):
    egresses: list[EgressStatus]


class HealthResponse(BaseModel):
    status: str
    backend: str
    cache_entries: int
    stats: dict[str, Any]
    egresses: list[EgressStatus]


class EgressCreate(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    proxy: str | None = None
    geo: str = Field(default="unknown", max_length=16)
    enabled: bool = True
    min_gap_seconds: float = Field(default=120.0, ge=0)
    daily_budget: int = Field(default=300, ge=1)
    test_first: bool = False


class EgressUpdate(BaseModel):
    proxy: str | None = None
    geo: str | None = Field(default=None, max_length=16)
    enabled: bool | None = None
    min_gap_seconds: float | None = Field(default=None, ge=0)
    daily_budget: int | None = Field(default=None, ge=1)


class EgressTestResult(BaseModel):
    ok: bool
    blocked: bool = False
    egress: str
    url: str
    http_status: int | None = None
    latency_ms: int | None = None
    error: str | None = None
    retry_after: int | None = None


class ApiClientCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    email: str | None = Field(default=None, max_length=200)
    notes: str | None = Field(default=None, max_length=500)
    daily_quota: int = Field(default=1000, ge=1)


class ApiClientUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    email: str | None = Field(default=None, max_length=200)
    notes: str | None = Field(default=None, max_length=500)
    active: bool | None = None
    daily_quota: int | None = Field(default=None, ge=1)


class ApiKeyCreate(BaseModel):
    label: str | None = Field(default=None, max_length=100)


class LoginRequest(BaseModel):
    email: str | None = Field(default=None, min_length=3, max_length=200)
    username: str | None = Field(default=None, min_length=3, max_length=64)
    password: str = Field(min_length=1, max_length=200)

    @model_validator(mode="after")
    def _identifier(self):
        if not self.email and not self.username:
            raise ValueError("email or username is required")
        return self

    @property
    def identifier(self) -> str:
        return self.username or self.email or ""


class RefreshRequest(BaseModel):
    refresh_token: str | None = Field(default=None, min_length=10)


class UserCreate(BaseModel):
    username: str | None = Field(default=None, min_length=3, max_length=64)
    email: str | None = Field(default=None, min_length=3, max_length=200)
    name: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=8, max_length=200)
    role: str = "user"
    daily_quota: int = Field(default=1000, ge=1)
    active: bool = True


class UserUpdate(BaseModel):
    username: str | None = Field(default=None, min_length=3, max_length=64)
    email: str | None = Field(default=None, min_length=3, max_length=200)
    name: str | None = Field(default=None, min_length=1, max_length=100)
    role: str | None = None
    daily_quota: int | None = Field(default=None, ge=1)
    active: bool | None = None


class PasswordUpdate(BaseModel):
    password: str = Field(min_length=8, max_length=200)
