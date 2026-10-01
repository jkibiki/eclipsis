from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class PortfolioCreate(BaseModel):
    symbol: str = Field(min_length=1, max_length=20)
    name: str | None = Field(default=None, max_length=255)
    quantity: Decimal = Field(gt=0, max_digits=15, decimal_places=6)
    avg_purchase_price: Decimal = Field(ge=0, max_digits=15, decimal_places=2)
    currency: str = Field(default="PLN", min_length=3, max_length=3)
    notes: str | None = None

    @field_validator("symbol", "currency", mode="before")
    @classmethod
    def normalize_code(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip().upper()
        return value


class PortfolioUpdate(BaseModel):
    quantity: Decimal = Field(gt=0, max_digits=15, decimal_places=6)
    avg_purchase_price: Decimal = Field(ge=0, max_digits=15, decimal_places=2)
    notes: str | None = None


class PortfolioResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    symbol: str
    name: str | None
    quantity: Decimal
    avg_purchase_price: Decimal
    currency: str
    purchase_date: datetime
    notes: str | None
    created_at: datetime
    updated_at: datetime


class PortfolioListResponse(BaseModel):
    total: int
    items: list[PortfolioResponse]
