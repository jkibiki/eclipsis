from datetime import date, datetime, timezone
from decimal import Decimal
from enum import Enum
from typing import Annotated, Literal

from pydantic import (
    AfterValidator, BaseModel, ConfigDict, Field, TypeAdapter, field_validator, model_validator,
)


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


class LedgerEventType(str, Enum):
    BUY = "BUY"
    SELL = "SELL"
    DIVIDEND = "DIVIDEND"


class LedgerEventCommon(BaseModel):
    model_config = ConfigDict(extra="forbid")

    symbol: str = Field(min_length=1, max_length=20, pattern=SYMBOL_PATTERN)
    broker: str = Field(min_length=1, max_length=100)
    account_type: Literal["STANDARD", "IKE"]
    commission_amount: Decimal = Field(default=Decimal("0"), ge=0, max_digits=24, decimal_places=8)
    commission_currency: Currency | None = None
    commission_fx_rate_to_base: Decimal | None = Field(default=None, gt=0, max_digits=24, decimal_places=12)
    fx_fee_amount: Decimal = Field(default=Decimal("0"), ge=0, max_digits=24, decimal_places=8)
    fx_fee_currency: Currency | None = None
    fx_fee_rate_to_base: Decimal | None = Field(default=None, gt=0, max_digits=24, decimal_places=12)
    currency: Currency
    fx_rate_to_base: Decimal | None = Field(default=None, gt=0, max_digits=24, decimal_places=12)
    occurred_at: datetime
    notes: str | None = None

    @field_validator("broker", mode="before")
    @classmethod
    def normalize_broker(cls, value: object) -> object:
        return value.strip().upper() if isinstance(value, str) else value

    @field_validator(
        "symbol", "currency", "commission_currency", "fx_fee_currency",
        mode="before",
    )
    @classmethod
    def normalize_code(cls, value: object) -> object:
        return _normalize_code(value)

    @field_validator("occurred_at")
    @classmethod
    def normalize_occurred_at(cls, value: datetime) -> datetime:
        if value.tzinfo is not None:
            value = value.astimezone(timezone.utc).replace(tzinfo=None)
        if value > datetime.now(timezone.utc).replace(tzinfo=None):
            raise ValueError("event date cannot be in the future")
        return value

    @model_validator(mode="after")
    def validate_costs(self) -> "LedgerEventCommon":
        if self.fx_fee_amount > 0 and self.fx_fee_currency is None:
            raise ValueError("fx_fee_currency is required for a conversion fee")
        return self


class LedgerTradeCreate(LedgerEventCommon):
    event_type: Literal["BUY", "SELL"]
    quantity: Decimal = Field(gt=0, max_digits=24, decimal_places=8)
    unit_price: Decimal = Field(ge=0, max_digits=20, decimal_places=4)


class LedgerDividendCreate(LedgerEventCommon):
    event_type: Literal["DIVIDEND"]
    gross_amount: Decimal | None = Field(default=None, gt=0, max_digits=24, decimal_places=8)
    net_amount: Decimal | None = Field(default=None, gt=0, max_digits=18, decimal_places=2)
    withholding_rate: Decimal | None = Field(default=None, ge=0, lt=1, max_digits=8, decimal_places=6)
    tax_amount: Decimal | None = Field(default=None, ge=0, max_digits=24, decimal_places=8)

    @model_validator(mode="after")
    def validate_dividend(self) -> "LedgerDividendCreate":
        if (self.gross_amount is None) == (self.net_amount is None):
            raise ValueError("dividends require exactly one of gross_amount or net_amount")
        if self.net_amount is not None:
            if self.tax_amount is not None:
                raise ValueError("net dividend input cannot also include tax_amount")
            if self.currency != "PLN" and self.withholding_rate is None:
                raise ValueError("foreign net dividends require an explicit withholding_rate")
        elif self.withholding_rate is not None or self.tax_amount is None:
            raise ValueError("gross dividends require reported tax_amount, not withholding_rate")
        elif self.tax_amount > self.gross_amount:
            raise ValueError("dividend tax cannot exceed gross_amount")
        return self


LedgerEventCreate = Annotated[
    LedgerTradeCreate | LedgerDividendCreate, Field(discriminator="event_type"),
]
ledger_event_adapter = TypeAdapter(LedgerEventCreate)


class AnnualTaxCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tax_year: int = Field(ge=1900, le=9999)
    amount: Decimal = Field(ge=0, max_digits=18, decimal_places=2)
    notes: str | None = None

    @field_validator("tax_year")
    @classmethod
    def completed_year(cls, value: int) -> int:
        if value >= datetime.now(timezone.utc).year:
            raise ValueError("tax_year must be a completed calendar year")
        return value


class AnnualTaxResponse(AnnualTaxCreate):
    model_config = ConfigDict(from_attributes=True)

    currency: Literal["PLN"]
    created_at: datetime


class AnnualTaxListResponse(BaseModel):
    total: int
    items: list[AnnualTaxResponse]


class LedgerCashFlowCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    direction: Literal["DEPOSIT", "WITHDRAWAL", "TAX_PAYMENT"]
    tax_year: int | None = Field(default=None, ge=1900, le=9999)
    broker: str = Field(min_length=1, max_length=100)
    account_type: Literal["STANDARD", "IKE"]
    amount: Decimal = Field(gt=0, max_digits=24, decimal_places=8)
    currency: Currency
    fx_rate_to_base: Decimal | None = Field(default=None, gt=0, max_digits=24, decimal_places=12)
    occurred_at: datetime
    notes: str | None = None

    @field_validator("broker", mode="before")
    @classmethod
    def normalize_broker(cls, value: object) -> object:
        return value.strip().upper() if isinstance(value, str) else value

    @field_validator("currency", mode="before")
    @classmethod
    def normalize_currency(cls, value: object) -> object:
        return _normalize_code(value)

    @field_validator("occurred_at")
    @classmethod
    def normalize_occurred_at(cls, value: datetime) -> datetime:
        if value.tzinfo is not None:
            value = value.astimezone(timezone.utc).replace(tzinfo=None)
        if value > datetime.now(timezone.utc).replace(tzinfo=None):
            raise ValueError("cash flow date cannot be in the future")
        return value

    @model_validator(mode="after")
    def require_fx_rate(self) -> "LedgerCashFlowCreate":
        from prices.service import get_base_currency

        base_currency = get_base_currency()
        if not self.broker:
            raise ValueError("broker cannot be blank")
        if self.direction == "TAX_PAYMENT":
            if self.tax_year is None or self.tax_year > self.occurred_at.year:
                raise ValueError("tax payments require a tax_year no later than their payment year")
        elif self.tax_year is not None:
            raise ValueError("tax_year applies only to TAX_PAYMENT")
        if self.currency == base_currency:
            if self.fx_rate_to_base not in (None, Decimal("1")):
                raise ValueError(
                    f"{base_currency} requires fx_rate_to_base = 1"
                )
            self.fx_rate_to_base = Decimal("1")
        elif self.fx_rate_to_base is None:
            raise ValueError(
                f"fx_rate_to_base is required when currency is not {base_currency}"
            )
        return self


class LedgerCashFlowResponse(LedgerCashFlowCreate):
    model_config = ConfigDict(from_attributes=True)

    id: int
    fx_rate_to_base: Decimal
    created_at: datetime


class LedgerCashFlowListResponse(BaseModel):
    total: int
    items: list[LedgerCashFlowResponse]


class LedgerResponseCommon(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    symbol: str
    broker: str | None
    account_type: Literal["STANDARD", "IKE"] | None
    commission_amount: Decimal = Field(validation_alias="fee_amount")
    commission_currency: str | None
    commission_fx_rate_to_base: Decimal | None
    fx_fee_amount: Decimal
    fx_fee_currency: str | None
    fx_fee_rate_to_base: Decimal | None
    currency: str
    fx_rate_to_base: Decimal
    occurred_at: datetime
    notes: str | None
    created_at: datetime


class LedgerTradeResponse(LedgerResponseCommon):
    event_type: Literal["BUY", "SELL"]
    quantity: Decimal
    unit_price: Decimal


class LedgerDividendResponse(LedgerResponseCommon):
    event_type: Literal["DIVIDEND"]
    gross_amount: Decimal
    net_amount: Decimal
    tax_amount: Decimal
    tax_source: str
    withholding_rate: Decimal | None


LedgerEventResponse = Annotated[
    LedgerTradeResponse | LedgerDividendResponse, Field(discriminator="event_type"),
]


class LedgerEventListResponse(BaseModel):
    total: int
    items: list[LedgerEventResponse]


class LedgerPosition(BaseModel):
    symbol: str
    broker: str | None
    account_type: Literal["STANDARD", "IKE"] | None
    currency: str
    quantity: Decimal
    cost_basis_base: Decimal
    realized_gain_base: Decimal
    dividends_net_base: Decimal
    fees_base: Decimal
    commissions_base: Decimal
    fx_fees_base: Decimal
    taxes_base: Decimal


class LedgerSummaryResponse(BaseModel):
    base_currency: Currency
    as_of: datetime
    positions: list[LedgerPosition]


class PortfolioPerformancePeriod(BaseModel):
    label: str
    start: date
    end: date
    value_start: Decimal | None
    value_end: Decimal | None
    cash_value_end: Decimal | None
    holdings_value_end: Decimal
    deposits: Decimal
    withdrawals: Decimal
    net_result: Decimal | None
    xirr: Decimal | None
    complete: bool
    missing_prices_or_fx: list[str]


class PortfolioAnnualPerformance(PortfolioPerformancePeriod):
    realized_income: Decimal
    tax_due: Decimal
    tax_paid: Decimal
    tax_remaining: Decimal


class PortfolioPerformanceResponse(BaseModel):
    base_currency: Currency
    as_of: date
    rolling_365_days: PortfolioPerformancePeriod
    annual: list[PortfolioAnnualPerformance]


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
