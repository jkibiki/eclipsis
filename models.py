from datetime import datetime
from sqlalchemy import Column, Integer, String, Float, Date, Boolean, DateTime, Text, ForeignKey, Numeric, UniqueConstraint, CheckConstraint, Index, JSON, inspect, text
from sqlalchemy.orm import declarative_base  # ← zmiana
from sqlalchemy.orm import sessionmaker
from sqlalchemy import create_engine
from sqlalchemy import MetaData, Table, select
import os

from dotenv import load_dotenv

# Read DATABASE_URL from a local, uncommitted .env file when present.
# Variables already set in the environment (e.g. by Docker Compose) win.
load_dotenv()

DATABASE_URL = os.getenv(
    "DATABASE_URL", 
    "postgresql+psycopg://postgres:mysecret@localhost:5432/eclipsis"
)

engine = create_engine(DATABASE_URL, echo=False)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


# ============================================================================
# Models
# ============================================================================

class Portfolio(Base):
    """Pozycja w portfelu"""
    __tablename__ = "portfolios"
    
    id = Column(Integer, primary_key=True)
    symbol = Column(String(20), unique=True, index=True, nullable=False)
    name = Column(String(255), nullable=True)
    quantity = Column(Numeric(13, 4), nullable=False)
    avg_purchase_price = Column(Numeric(17, 4), nullable=False)
    currency = Column(String(3), default="PLN")
    purchase_date = Column(DateTime, default=datetime.utcnow)
    notes = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class Instrument(Base):
    """Instrument finansowy (ETF, akcja, obligacja, itp.)"""
    __tablename__ = "instruments"
    
    id = Column(Integer, primary_key=True)
    symbol = Column(String(20), unique=True, index=True, nullable=False)
    name = Column(String(255), nullable=False)
    isin = Column(String(20), nullable=True, unique=True)
    asset_type = Column(String(50), nullable=False)  # ETF, STOCK, BOND, CRYPTO, etc.
    currency = Column(String(3), default="PLN")
    nominal_currency = Column(String(3), nullable=True)
    economic_currency = Column(String(3), nullable=True)
    data_source = Column(String(50), nullable=True)  # yfinance, investing.com, etc.
    notes = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class PriceHistory(Base):
    """Ceny pobierane od dostawców (np. Twelve Data); czasy w UTC."""
    __tablename__ = "price_history"

    id = Column(Integer, primary_key=True)
    symbol = Column(String(20), index=True, nullable=False)  # np. AAPL, EUR/PLN
    price = Column(Numeric(24, 8), nullable=False)
    currency = Column(String(3), nullable=True)
    timestamp = Column(DateTime, index=True, nullable=False)  # czas notowania (UTC)
    source = Column(String(50), nullable=False)  # np. twelvedata
    fetched_at = Column(DateTime, default=datetime.utcnow, nullable=False)  # czas pobrania (UTC)
    trading_date = Column(Date, nullable=True)
    instrument_id = Column(Integer, ForeignKey("instruments.id"), nullable=True)
    adjusted = Column(Boolean, nullable=True)  # None = source does not specify

    @property
    def retrieved_at(self):
        return self.fetched_at

    __table_args__ = (
        UniqueConstraint(
            "symbol", "timestamp", "source",
            name="uq_price_history_symbol_timestamp_source",
        ),
    )


class Transaction(Base):
    """Historia transakcji portfela"""
    __tablename__ = "transactions"
    
    id = Column(Integer, primary_key=True)
    portfolio_id = Column(Integer, ForeignKey("portfolios.id"), nullable=False)
    symbol = Column(String(20), nullable=False)
    transaction_type = Column(String(10), nullable=False)  # BUY, SELL, DIVIDEND
    quantity = Column(Numeric(13, 4), nullable=False)
    price = Column(Numeric(17, 4), nullable=False)
    total = Column(Numeric(18, 2), nullable=False)
    currency = Column(String(3), default="PLN")
    date = Column(DateTime, nullable=False)
    notes = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)


class PortfolioLedgerEvent(Base):
    """Append-only financial events for the next-generation portfolio ledger."""

    __tablename__ = "portfolio_ledger_events"

    id = Column(Integer, primary_key=True)
    event_type = Column(String(24), nullable=False, index=True)
    symbol = Column(String(20), nullable=False, index=True)
    broker = Column(String(100), nullable=True)
    account_type = Column(String(10), nullable=True)
    quantity = Column(Numeric(24, 8), nullable=True)
    unit_price = Column(Numeric(24, 8), nullable=True)
    gross_amount = Column(Numeric(24, 8), nullable=True)
    fee_amount = Column(Numeric(24, 8), nullable=False, default=0)
    commission_currency = Column(String(3), nullable=True)
    commission_fx_rate_to_base = Column(Numeric(24, 12), nullable=True)
    fx_fee_amount = Column(Numeric(24, 8), nullable=False, default=0)
    fx_fee_currency = Column(String(3), nullable=True)
    fx_fee_rate_to_base = Column(Numeric(24, 12), nullable=True)
    tax_amount = Column(Numeric(24, 8), nullable=False, default=0)
    tax_source = Column(String(24), nullable=False, default="reported")
    withholding_rate = Column(Numeric(8, 6), nullable=True)
    currency = Column(String(3), nullable=False)
    fx_rate_to_base = Column(Numeric(24, 12), nullable=False, default=1)
    occurred_at = Column(DateTime, nullable=False, index=True)
    notes = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    @property
    def net_amount(self):
        return self.gross_amount - self.tax_amount if self.gross_amount is not None else None

    __table_args__ = (
        CheckConstraint(
            "event_type IN ('BUY', 'SELL', 'DIVIDEND')",
            name="ck_portfolio_ledger_event_type",
        ),
        CheckConstraint("fee_amount >= 0 AND tax_amount >= 0", name="ck_ledger_costs_nonnegative"),
        CheckConstraint("fx_fee_amount >= 0", name="ck_ledger_fx_fee_nonnegative"),
        CheckConstraint(
            "account_type IS NULL OR account_type IN ('STANDARD', 'IKE')",
            name="ck_ledger_account_type",
        ),
        CheckConstraint(
            "commission_fx_rate_to_base IS NULL OR commission_fx_rate_to_base > 0",
            name="ck_ledger_commission_fx_positive",
        ),
        CheckConstraint(
            "fx_fee_rate_to_base IS NULL OR fx_fee_rate_to_base > 0",
            name="ck_ledger_fx_fee_rate_positive",
        ),
        CheckConstraint("quantity IS NULL OR quantity > 0", name="ck_ledger_quantity_positive"),
        CheckConstraint("unit_price IS NULL OR unit_price >= 0", name="ck_ledger_price_nonnegative"),
        CheckConstraint("gross_amount IS NULL OR gross_amount > 0", name="ck_ledger_amount_positive"),
        CheckConstraint("fx_rate_to_base > 0", name="ck_ledger_fx_positive"),
        CheckConstraint(
            "(event_type IN ('BUY', 'SELL') "
            "AND quantity IS NOT NULL AND unit_price IS NOT NULL AND gross_amount IS NULL) "
            "OR (event_type = 'DIVIDEND' AND quantity IS NULL "
            "AND unit_price IS NULL AND gross_amount IS NOT NULL)",
            name="ck_ledger_event_fields",
        ),
    )


class PortfolioAnnualTax(Base):
    """Manually reported annual income tax, independent of instrument trades."""

    __tablename__ = "portfolio_annual_taxes"

    tax_year = Column(Integer, primary_key=True)
    amount = Column(Numeric(18, 2), nullable=False)
    currency = Column(String(3), nullable=False, default="PLN")
    notes = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    __table_args__ = (
        CheckConstraint("amount >= 0", name="ck_annual_tax_amount"),
        CheckConstraint("tax_year >= 1900 AND tax_year <= 9999", name="ck_annual_tax_year"),
        CheckConstraint("currency = 'PLN'", name="ck_annual_tax_currency"),
    )


class PortfolioCashFlow(Base):
    """External cash movements into or out of a broker account."""

    __tablename__ = "portfolio_cash_flows"

    id = Column(Integer, primary_key=True)
    direction = Column(String(12), nullable=False)
    tax_year = Column(Integer, nullable=True)
    broker = Column(String(100), nullable=False)
    account_type = Column(String(10), nullable=False)
    amount = Column(Numeric(24, 8), nullable=False)
    currency = Column(String(3), nullable=False)
    fx_rate_to_base = Column(Numeric(24, 12), nullable=False, default=1)
    occurred_at = Column(DateTime, nullable=False, index=True)
    notes = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    __table_args__ = (
        CheckConstraint(
            "direction IN ('DEPOSIT', 'WITHDRAWAL', 'TAX_PAYMENT')",
            name="ck_cash_flow_direction",
        ),
        CheckConstraint(
            "(direction = 'TAX_PAYMENT' AND tax_year IS NOT NULL) OR "
            "(direction != 'TAX_PAYMENT' AND tax_year IS NULL)",
            name="ck_cash_flow_tax_year",
        ),
        CheckConstraint("account_type IN ('STANDARD', 'IKE')", name="ck_cash_flow_account_type"),
        CheckConstraint("amount > 0", name="ck_cash_flow_amount"),
        CheckConstraint("fx_rate_to_base > 0", name="ck_cash_flow_fx_positive"),
    )


class WatchedInstrument(Base):
    """Instrumenty obserwowane (ale nie w portfelu)"""
    __tablename__ = "watched_instruments"
    
    id = Column(Integer, primary_key=True)
    symbol = Column(String(20), unique=True, index=True, nullable=False)
    name = Column(String(255), nullable=True)
    asset_type = Column(String(50), nullable=True)
    reason = Column(Text, nullable=True)  # Dlaczego obserwujesz?
    added_at = Column(DateTime, default=datetime.utcnow)


class Briefing(Base):
    """Historical briefing artifacts; timestamps are stored as naive UTC."""
    __tablename__ = "briefings"

    id = Column(Integer, primary_key=True)
    report_type = Column(String(30), nullable=False)
    scope_type = Column(String(30), nullable=False)
    instrument_id = Column(Integer, ForeignKey("instruments.id"), nullable=True)
    as_of = Column(DateTime, nullable=False)
    generated_at = Column(DateTime, nullable=False)
    status = Column(String(20), nullable=False)
    title = Column(Text, nullable=False)
    summary = Column(Text, nullable=False)
    rendered_markdown = Column(Text, nullable=False)
    payload = Column(JSON, nullable=False)
    previous_briefing_id = Column(Integer, ForeignKey("briefings.id"), nullable=True)
    model_name = Column(String(255), nullable=True)
    prompt_template_version = Column(String(100), nullable=True)
    delivery_channel = Column(String(50), nullable=True)
    delivery_status = Column(String(30), nullable=True)
    sent_at = Column(DateTime, nullable=True)

    __table_args__ = (
        CheckConstraint(
            "(report_type = 'instrument_note' AND scope_type = 'instrument' "
            "AND instrument_id IS NOT NULL) OR "
            "(report_type IN ('daily_digest', 'weekly_digest') "
            "AND scope_type IN ('portfolio', 'watchlist', 'portfolio_watchlist') "
            "AND instrument_id IS NULL)",
            name="ck_briefing_report_scope",
        ),
        CheckConstraint(
            "status IN ('ready', 'partial', 'failed')", name="ck_briefing_status",
        ),
        Index(
            "ix_briefing_previous",
            "report_type", "scope_type", "instrument_id", "as_of",
        ),
    )


class BriefingInstrument(Base):
    """Inclusion snapshot; an instrument may have both inclusion reasons."""
    __tablename__ = "briefing_instruments"

    id = Column(Integer, primary_key=True)
    briefing_id = Column(Integer, ForeignKey("briefings.id"), nullable=False, index=True)
    instrument_id = Column(Integer, ForeignKey("instruments.id"), nullable=False, index=True)
    included_reason = Column(String(20), nullable=False)
    position_weight = Column(Numeric(12, 10), nullable=True)

    __table_args__ = (
        UniqueConstraint(
            "briefing_id", "instrument_id", "included_reason",
            name="uq_briefing_instrument_reason",
        ),
        CheckConstraint(
            "included_reason IN ('portfolio', 'watchlist')",
            name="ck_briefing_included_reason",
        ),
        CheckConstraint(
            "position_weight IS NULL OR (position_weight >= 0 AND position_weight <= 1)",
            name="ck_briefing_position_weight",
        ),
    )


class Log(Base):
    """Wpisy logów aplikacji (zapisywane przez logging_config.DatabaseLogHandler)"""
    __tablename__ = "logs"

    id = Column(Integer, primary_key=True)
    level = Column(String(20), index=True, nullable=False)  # DEBUG, INFO, WARNING, ERROR, CRITICAL
    logger_name = Column(String(100), nullable=False)
    message = Column(Text, nullable=False)
    exception = Column(Text, nullable=True)  # Sformatowany traceback
    user_action = Column(String(255), nullable=True)  # np. portfolio.create
    endpoint = Column(String(255), nullable=True)  # np. POST /portfolio
    timestamp = Column(DateTime, default=datetime.utcnow, index=True, nullable=False)


class ApiUsage(Base):
    """Dzienny licznik wywołań zewnętrznych API (np. Gemini), wspólny dla procesów"""
    __tablename__ = "api_usage"

    id = Column(Integer, primary_key=True)
    service = Column(String(50), nullable=False)
    day = Column(Date, nullable=False)
    count = Column(Integer, nullable=False, default=0)
    updated_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    __table_args__ = (
        UniqueConstraint("service", "day", name="uq_api_usage_service_day"),
    )


class GeminiUsageEvent(Base):
    """Per-attempt metadata and conservative Search reservations; naive UTC."""
    __tablename__ = "gemini_usage_events"

    id = Column(String(64), primary_key=True)
    started_at = Column(DateTime, nullable=False, index=True)
    completed_at = Column(DateTime, nullable=True)
    model = Column(String(255), nullable=False, index=True)
    model_version = Column(String(255), nullable=True)
    request_id = Column(String(64), nullable=True)
    purpose = Column(String(40), nullable=False, default="other", server_default="other")
    http_sent = Column(Boolean, nullable=True, default=False)
    source = Column(String(40), nullable=False, default="api")
    status = Column(String(20), nullable=False)
    http_status = Column(Integer, nullable=True)
    error_kind = Column(String(40), nullable=True)
    latency_ms = Column(Integer, nullable=True)
    input_tokens = Column(Integer, nullable=True)
    output_tokens = Column(Integer, nullable=True)
    thinking_tokens = Column(Integer, nullable=True)
    total_tokens = Column(Integer, nullable=True)
    cached_tokens = Column(Integer, nullable=True)
    search_enabled = Column(Boolean, nullable=False)
    search_queries = Column(Integer, nullable=True)
    search_units = Column(Integer, nullable=False, default=0)

    __table_args__ = (
        CheckConstraint("search_units >= 0", name="ck_gemini_search_units"),
    )


# ============================================================================
# Inicjalizacja bazy
# ============================================================================

def init_db():
    """Utwórz wszystkie tabele"""
    drop_unused_legacy_tables(engine)
    Base.metadata.create_all(bind=engine)
    upgrade_portfolio_ledger(bind=engine)
    upgrade_instrument_currencies(engine)
    upgrade_financial_precision(engine)
    upgrade_price_history(engine)
    upgrade_gemini_usage_events(engine)
    print("✅ Tabele utworzone w PostgreSQL")


def upgrade_portfolio_ledger(bind):
    """Remove the experimental opening-balance contract without deleting data."""
    with bind.begin() as connection:
        if connection.dialect.name == "postgresql":
            connection.execute(text("SET LOCAL lock_timeout = '5s'"))
            connection.execute(text(
                "LOCK TABLE portfolio_ledger_events IN ACCESS EXCLUSIVE MODE"
            ))
        columns = {column["name"] for column in inspect(connection).get_columns("portfolio_ledger_events")}
        additions = {
            "broker": "VARCHAR(100)",
            "account_type": "VARCHAR(10) CHECK (account_type IN ('STANDARD', 'IKE'))",
            "commission_currency": "VARCHAR(3)",
            "commission_fx_rate_to_base": "NUMERIC(24,12)",
            "fx_fee_amount": "NUMERIC(24,8) NOT NULL DEFAULT 0 CHECK (fx_fee_amount >= 0)",
            "fx_fee_currency": "VARCHAR(3)",
            "fx_fee_rate_to_base": "NUMERIC(24,12)",
            "tax_source": "VARCHAR(24) NOT NULL DEFAULT 'reported'",
            "withholding_rate": "NUMERIC(8,6)",
        }
        for name, definition in additions.items():
            if name not in columns:
                connection.execute(text(
                    f"ALTER TABLE portfolio_ledger_events ADD COLUMN {name} {definition}"
                ))
        if connection.scalar(text(
            "SELECT 1 FROM portfolio_ledger_events "
            "WHERE event_type = 'OPENING_BALANCE' LIMIT 1"
        )) is not None:
            raise ValueError(
                "Ledger contains OPENING_BALANCE events; replace them with actual "
                "purchase history before upgrading"
            )
        if connection.dialect.name == "postgresql":
            constraints = inspect(connection).get_check_constraints("portfolio_ledger_events")
            for constraint in constraints:
                if "OPENING_BALANCE" in constraint["sqltext"]:
                    name = constraint["name"]
                    target = next(
                        item for item in PortfolioLedgerEvent.__table__.constraints
                        if item.name == name
                    )
                    connection.execute(text(
                        f'ALTER TABLE portfolio_ledger_events DROP CONSTRAINT "{name}"'
                    ))
                    connection.execute(text(
                        f'ALTER TABLE portfolio_ledger_events ADD CONSTRAINT "{name}" '
                        f'CHECK ({target.sqltext})'
                    ))


def drop_unused_legacy_tables(bind):
    with bind.begin() as connection:
        existing = set(inspect(connection).get_table_names())
        names = [name for name in ("reports", "price_observations") if name in existing]
        if not names:
            return
        if connection.dialect.name == "postgresql":
            connection.execute(text("SET LOCAL lock_timeout = '5s'"))
            for name in names:
                connection.execute(text(f'LOCK TABLE "{name}" IN ACCESS EXCLUSIVE MODE'))
        metadata = MetaData()
        tables = [Table(name, metadata, autoload_with=connection) for name in names]
        for table in tables:
            if connection.execute(select(table).limit(1)).first() is not None:
                raise RuntimeError(f"Refusing to drop non-empty legacy table: {table.name}")
        for table in tables:
            table.drop(connection)


def upgrade_instrument_currencies(bind):
    """Leave overrides NULL so legacy instruments follow subsequent currency edits."""
    with bind.begin() as connection:
        columns = {column["name"] for column in inspect(connection).get_columns("instruments")}
        for name in ("nominal_currency", "economic_currency"):
            if name not in columns:
                connection.execute(text(
                    f"ALTER TABLE instruments ADD COLUMN {name} VARCHAR(3)"
                ))


def upgrade_financial_precision(bind):
    targets = {
        "portfolios": {"quantity": Numeric(13, 4), "avg_purchase_price": Numeric(17, 4)},
        "transactions": {"quantity": Numeric(13, 4), "price": Numeric(17, 4)},
    }
    with bind.begin() as connection:
        changes = []
        for table, fields in targets.items():
            columns = {column["name"]: column["type"] for column in inspect(connection).get_columns(table)}
            for name, target in fields.items():
                current = columns[name]
                if (getattr(current, "precision", None), getattr(current, "scale", None)) != (
                    target.precision, target.scale,
                ):
                    changes.append((table, name, target))
        if not changes:
            return
        if bind.dialect.name == "postgresql":
            connection.execute(text("LOCK TABLE portfolios, transactions IN ACCESS EXCLUSIVE MODE"))
        for table, name, target in changes:
            if connection.scalar(text(
                f"SELECT 1 FROM {table} WHERE {name} <> ROUND({name}, 4) LIMIT 1"
            )) is not None:
                raise ValueError(
                    f"Cannot migrate {table}.{name}: existing values exceed four decimal places; "
                    "review them explicitly before changing precision"
                )
        if bind.dialect.name == "postgresql":
            for table, name, target in changes:
                connection.execute(text(
                    f"ALTER TABLE {table} ALTER COLUMN {name} TYPE NUMERIC({target.precision}, 4)"
                ))


def upgrade_price_history(bind):
    """Idempotent upgrade for installations created before provider audit fields."""
    columns = {column["name"] for column in inspect(bind).get_columns("price_history")}
    additions = {
        "trading_date": "DATE",
        "instrument_id": "INTEGER REFERENCES instruments(id)",
        "adjusted": "BOOLEAN",
    }
    with bind.begin() as connection:
        for name, definition in additions.items():
            if name not in columns:
                connection.execute(text(
                    f"ALTER TABLE price_history ADD COLUMN {name} {definition}"
                ))
        connection.execute(text(
            "UPDATE price_history SET trading_date = CAST(timestamp AS DATE) "
            "WHERE trading_date IS NULL"
            if bind.dialect.name == "postgresql" else
            "UPDATE price_history SET trading_date = date(timestamp) "
            "WHERE trading_date IS NULL"
        ))
        connection.execute(text(
            "UPDATE price_history SET instrument_id = "
            "(SELECT id FROM instruments WHERE instruments.symbol = price_history.symbol) "
            "WHERE instrument_id IS NULL"
        ))


def upgrade_gemini_usage_events(bind):
    """Add purpose and request-sent metadata to existing Gemini usage rows."""
    columns = {column["name"] for column in inspect(bind).get_columns("gemini_usage_events")}
    additions = {
        "purpose": "VARCHAR(40) NOT NULL DEFAULT 'legacy'",
        "http_sent": "BOOLEAN",
    }
    with bind.begin() as connection:
        for name, definition in additions.items():
            if name not in columns:
                connection.execute(text(
                    f"ALTER TABLE gemini_usage_events ADD COLUMN {name} {definition}"
                ))
        connection.execute(text(
            "UPDATE gemini_usage_events SET http_sent = TRUE "
            "WHERE http_sent IS NULL AND (status = 'success' OR http_status IS NOT NULL)"
        ))


def get_db():
    """Dependency dla FastAPI"""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


if __name__ == "__main__":
    init_db()