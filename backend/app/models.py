from datetime import date, datetime
from typing import List, Optional
from decimal import Decimal
from uuid import UUID
from pydantic import BaseModel, Field, computed_field, field_validator
from app.services.asset_classes import normalize_asset_class, equity_analytics_supported

class ETFBase(BaseModel):
    isin: str  # Required - primary identifier
    name: str
    provider: Optional[str] = None
    domicile: Optional[str] = None
    ter: Optional[Decimal] = None
    fund_size: Optional[int] = None
    valid_date: date = Field(default_factory=date.today)
    benchmark: Optional[str] = None
    currency: Optional[str] = None
    dividend_policy: Optional[str] = None
    hedged: Optional[bool] = None
    listings: Optional[dict] = None

class ETFCreate(ETFBase):
    pass

class ETFResponse(ETFBase):
    id: UUID
    valid_date: date = Field(default_factory=date.today)
    asset_class: str = "Unknown"

    @field_validator("asset_class", mode="before")
    @classmethod
    def normalize_asset(cls, value):
        return normalize_asset_class(value)

    @computed_field
    @property
    def equity_analytics_supported(self) -> bool:
        return equity_analytics_supported(self.asset_class)

    fund_size_usd: Optional[float] = None
    fund_size_currency: Optional[str] = None
    fund_id: Optional[UUID] = None
    fund_name: Optional[str] = None
    fund_currency: Optional[str] = None
    shares_outstanding: Optional[int] = None
    nav: Optional[float] = None
    share_classes_complete: Optional[bool] = None
    num_constituents: Optional[int] = None
    holdings_count: Optional[int] = None
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True

class HoldingBase(BaseModel):
    date: date
    instrument_isin: str
    instrument_name: str
    weight: Decimal
    country: Optional[str] = None
    sector: Optional[str] = None
    currency: Optional[str] = None

class HoldingCreate(HoldingBase):
    etf_id: UUID

class HoldingResponse(HoldingBase):
    id: UUID
    etf_id: UUID
    created_at: datetime

    class Config:
        from_attributes = True

class AllocationBase(BaseModel):
    date: date
    type: str
    bucket: str
    weight: Decimal

class AllocationCreate(AllocationBase):
    etf_id: UUID

class AllocationResponse(AllocationBase):
    id: UUID
    etf_id: UUID
    created_at: datetime

    class Config:
        from_attributes = True

class PerformanceBase(BaseModel):
    date: date
    nav: Optional[Decimal] = None
    close_price: Optional[Decimal] = None
    currency: Optional[str] = None
    dividend: Optional[Decimal] = None

class PerformanceCreate(PerformanceBase):
    etf_id: UUID

class PerformanceResponse(PerformanceBase):
    id: UUID
    etf_id: UUID
    created_at: datetime

    class Config:
        from_attributes = True

class OverlapRequest(BaseModel):
    etf_ids: List[str]
    date: Optional[date] = None

class RiskMetricsRequest(BaseModel):
    etf_ids: List[str]

class OverlapResponse(BaseModel):
    matrix: dict
    common_holdings: List[dict]

class ExposureRequest(BaseModel):
    portfolio: List[dict]

class ExposureResponse(BaseModel):
    sectors: dict
    countries: dict
    currencies: dict

class SimilarityResponse(BaseModel):
    similar_etfs: List[dict]

class HealthResponse(BaseModel):
    status: str
    database: str
    timestamp: datetime
