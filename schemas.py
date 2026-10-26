from datetime import date, datetime, timezone
from decimal import Decimal
from enum import Enum
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, field_validator


CURRENCY_PATTERN = r"^[A-Z]{3}$"
SYMBOL_PATTERN = r"^(?:[A-Z0-9]+(?:[.-][A-Z0-9]+)*|[A-Z]{3}/[A-Z]{3})$"
ISIN_PATTERN = r"^[A-Z]{2}[A-Z0-9]{9}[0-9]$"

Currency = Annotated[str, Field(min_length=3, max_length=3, pattern=CURRENCY_PATTERN)]
Quantity = Annotated[Decimal, Field(gt=0, max_digits=13, decimal_places=4)]
Price = Annotated[Decimal, Field(ge=0, max_digits=17, decimal_places=4)]


def _normalize_code(value: object) -> object:
    if isinstance(value, str):
        return value.strip().upper()
    return value


class PortfolioCreate(BaseModel):
    symbol: str = Field(min_length=1, max_length=20, pattern=SYMBOL_PATTERN)
    name: str | None = Field(default=None, max_length=255)
    quantity: Quantity
    avg_purchase_price: Price
    currency: Currency = "PLN"
    notes: str | None = None

    @field_validator("symbol", "currency", mode="before")
    @classmethod
    def normalize_code(cls, value: object) -> object:
        return _normalize_code(value)


class PortfolioUpdate(BaseModel):
    quantity: Quantity
    avg_purchase_price: Price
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


class AssetType(str, Enum):
    ETF = "ETF"
    STOCK = "STOCK"
    BOND = "BOND"
    FUND = "FUND"
    CRYPTO = "CRYPTO"
    COMMODITY = "COMMODITY"
    CASH = "CASH"
    FOREX = "FOREX"
    OTHER = "OTHER"


class InstrumentCreate(BaseModel):
    symbol: str = Field(min_length=1, max_length=20, pattern=SYMBOL_PATTERN)
    name: str = Field(min_length=1, max_length=255)
    isin: str | None = Field(default=None, pattern=ISIN_PATTERN)
    asset_type: AssetType
    currency: Currency = "PLN"
    nominal_currency: Currency | None = None
    economic_currency: Currency | None = None
    data_source: str | None = Field(default=None, max_length=50)
    notes: str | None = None

    @field_validator(
        "symbol", "isin", "asset_type", "currency",
        "nominal_currency", "economic_currency", mode="before",
    )
    @classmethod
    def normalize_code(cls, value: object) -> object:
        return _normalize_code(value)

    @field_validator("name", mode="before")
    @classmethod
    def strip_name(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value


class InstrumentUpdate(BaseModel):
    """Partial update; the symbol is immutable because prices reference it."""

    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=255)
    isin: str | None = Field(default=None, pattern=ISIN_PATTERN)
    asset_type: AssetType | None = None
    currency: Currency | None = None
    nominal_currency: Currency | None = None
    economic_currency: Currency | None = None
    data_source: str | None = Field(default=None, max_length=50)
    notes: str | None = None

    @field_validator(
        "isin", "asset_type", "currency",
        "nominal_currency", "economic_currency", mode="before",
    )
    @classmethod
    def normalize_code(cls, value: object) -> object:
        return _normalize_code(value)

    @field_validator("name", mode="before")
    @classmethod
    def strip_name(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value

    @field_validator("name", "asset_type", "currency")
    @classmethod
    def reject_null(cls, value: object) -> object:
        if value is None:
            raise ValueError("field cannot be null")
        return value


class InstrumentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    symbol: str
    name: str
    isin: str | None
    asset_type: str
    currency: str | None
    nominal_currency: str | None = None
    economic_currency: str | None = None
    data_source: str | None
    notes: str | None
    created_at: datetime
    updated_at: datetime


class InstrumentListResponse(BaseModel):
    total: int
    items: list[InstrumentResponse]


class WatchlistItemResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    symbol: str
    name: str | None
    asset_type: str | None
    reason: str | None
    added_at: datetime


class WatchlistResponse(BaseModel):
    total: int
    items: list[WatchlistItemResponse]


class WatchlistCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    symbol: str = Field(min_length=1, max_length=20, pattern=SYMBOL_PATTERN)
    name: str | None = Field(default=None, max_length=255)
    asset_type: AssetType | None = None
    reason: str | None = Field(default=None, max_length=2000)

    @field_validator("symbol", mode="before")
    @classmethod
    def normalize_symbol(cls, value: object) -> object:
        return _normalize_code(value)

    @field_validator("name", mode="before")
    @classmethod
    def strip_name(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value


class WatchlistUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, max_length=255)
    asset_type: AssetType | None = None
    reason: str | None = Field(default=None, max_length=2000)

    @field_validator("name", mode="before")
    @classmethod
    def strip_name(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value


class TransactionType(str, Enum):
    BUY = "BUY"
    SELL = "SELL"
    DIVIDEND = "DIVIDEND"


class TransactionCreate(BaseModel):
    """BUY/SELL: quantity = units, price = unit price.
    DIVIDEND: quantity = units held, price = dividend per unit."""

    symbol: str = Field(min_length=1, max_length=20)
    transaction_type: TransactionType
    quantity: Quantity
    price: Price
    currency: Currency | None = None
    date: datetime | None = None
    notes: str | None = None

    @field_validator("symbol", "transaction_type", "currency", mode="before")
    @classmethod
    def normalize_code(cls, value: object) -> object:
        return _normalize_code(value)

    @field_validator("date")
    @classmethod
    def normalize_date(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is not None:
            value = value.astimezone(timezone.utc).replace(tzinfo=None)
        if value > datetime.now(timezone.utc).replace(tzinfo=None):
            raise ValueError("transaction date cannot be in the future")
        return value


class TransactionUpdate(BaseModel):
    """Only non-financial metadata may change; the ledger is append-only."""

    model_config = ConfigDict(extra="forbid")

    notes: str | None


class TransactionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    portfolio_id: int
    symbol: str
    transaction_type: TransactionType
    quantity: Decimal
    price: Decimal
    total: Decimal
    currency: str | None
    date: datetime
    notes: str | None
    created_at: datetime


class TransactionListResponse(BaseModel):
    total: int
    items: list[TransactionResponse]


class LogLevel(str, Enum):
    DEBUG = "DEBUG"
    INFO = "INFO"
    WARNING = "WARNING"
    ERROR = "ERROR"
    CRITICAL = "CRITICAL"


class LogResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    level: str
    logger_name: str
    message: str
    exception: str | None
    user_action: str | None
    endpoint: str | None
    timestamp: datetime


class LogListResponse(BaseModel):
    total: int
    items: list[LogResponse]


class LogSummaryResponse(BaseModel):
    since: datetime
    total: int
    counts: dict[str, int]


def _as_utc(value: datetime) -> datetime:
    """Stored timestamps are naive UTC; expose them with an explicit offset."""
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


UtcDatetime = Annotated[datetime, AfterValidator(_as_utc)]


class PriceItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    symbol: str
    price: Decimal
    currency: str | None
    timestamp: UtcDatetime
    source: str
    adjusted: bool | None = None


class PriceHistoryItem(PriceItem):
    fetched_at: UtcDatetime
    retrieved_at: UtcDatetime
    trading_date: date | None
    instrument_id: int | None


class InstrumentPricesResponse(BaseModel):
    symbol: str
    base_currency: str
    last_updated: UtcDatetime | None
    latest: PriceHistoryItem | None
    fx_rate: Decimal | None
    latest_price_in_base_currency: Decimal | None
    total: int
    items: list[PriceHistoryItem]


class PriceRefreshFailure(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    symbol: str
    reason: str


class PriceRefreshResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    base_currency: str
    started_at: UtcDatetime
    finished_at: UtcDatetime
    requested: list[str]
    refreshed: list[PriceItem]
    failed: list[PriceRefreshFailure]
