import re
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from logging_config import get_logger
from instrument_logging import instrument_label, instrument_log_context
from models import Instrument, PriceHistory, PriceObservation, get_db
from prices.fx import ensure_fx_pairs, instrument_currencies
from prices.providers import (
    TWELVE_DATA_SOURCE,
    MissingPriceDataError,
    PriceProviderError,
    SymbolNotFoundError,
    TwelveDataProvider,
)
from prices.service import (
    convert_to_base,
    get_base_currency,
    get_price_provider,
    latest_fx_rate,
)
from prices.router import PriceProviderRouter
from schemas import (
    CURRENCY_PATTERN,
    SYMBOL_PATTERN,
    AssetType,
    InstrumentCreate,
    InstrumentListResponse,
    InstrumentPricesResponse,
    InstrumentResponse,
    InstrumentUpdate,
)

router = APIRouter(prefix="/instruments", tags=["instruments"])
logger = get_logger("routes.instruments")

DUPLICATE_DETAIL = "Instrument symbol or ISIN already exists"
PRICE_HISTORY_DETAIL = "Instrument cannot be deleted while price history exists"
CURRENCY_RE = re.compile(CURRENCY_PATTERN)
SYMBOL_RE = re.compile(SYMBOL_PATTERN)


def _normalize_symbol(symbol: str) -> str:
    symbol = symbol.strip().upper()
    if len(symbol) > 20 or not SYMBOL_RE.fullmatch(symbol):
        raise HTTPException(status_code=422, detail="Invalid instrument symbol")
    return symbol


def _get_instrument(db: Session, symbol: str) -> Instrument:
    symbol = _normalize_symbol(symbol)
    instrument = db.scalar(
        select(Instrument).where(Instrument.symbol == symbol)
    )
    if instrument is None:
        logger.debug("Instrument not found: symbol=%s", symbol)
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Instrument not found",
        )
    return instrument


def _ensure_isin_available(
    db: Session,
    isin: str | None,
    user_action: str,
    label: str,
    instrument_id: int | None = None,
) -> None:
    if isin is None:
        return
    query = select(Instrument.id).where(Instrument.isin == isin)
    if instrument_id is not None:
        query = query.where(Instrument.id != instrument_id)
    if db.scalar(query) is not None:
        logger.warning(
            "Instrument rejected, ISIN already exists: isin=%s symbol=%s",
            isin,
            label,
            extra={"user_action": user_action},
        )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=DUPLICATE_DETAIL
        )


def _verify_symbol(
    provider: TwelveDataProvider | PriceProviderRouter | None, payload: InstrumentCreate
) -> str | None:
    """Verify symbol coverage through the configured provider routing."""
    if provider is None or payload.asset_type == AssetType.CASH:
        return None
    if (
        not isinstance(provider, PriceProviderRouter)
        and (payload.data_source or TWELVE_DATA_SOURCE).lower() != TWELVE_DATA_SOURCE
    ):
        return None
    provider_name = "configured providers" if isinstance(provider, PriceProviderRouter) else "Twelve Data"
    try:
        with instrument_log_context(payload.symbol, payload.name):
            quote = provider.get_daily_quote(payload.symbol)
    except SymbolNotFoundError as exc:
        logger.warning(
            "Instrument rejected, symbol unknown to providers: symbol=%s (%s)",
            instrument_label(payload.symbol, payload.name),
            exc,
            extra={"user_action": "instrument.create"},
        )
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Symbol {payload.symbol} not found in {provider_name}",
        ) from None
    except MissingPriceDataError:
        if isinstance(provider, PriceProviderRouter):
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Symbol could not be verified; try again later",
            ) from None
        return None
    except PriceProviderError as exc:
        logger.warning(
            "Instrument not created, symbol could not be verified: symbol=%s (%s)",
            instrument_label(payload.symbol, payload.name),
            exc,
            extra={"user_action": "instrument.create"},
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Symbol could not be verified in {provider_name}; try again later",
        ) from None
    if quote.currency is None or not CURRENCY_RE.match(quote.currency):
        return None
    if "currency" not in payload.model_fields_set:
        return quote.currency
    if quote.currency != payload.currency:
        logger.warning(
            "Instrument currency differs from provider: symbol=%s "
            "currency=%s provider_currency=%s",
            instrument_label(payload.symbol, payload.name),
            payload.currency,
            quote.currency,
            extra={"user_action": "instrument.create"},
        )
    return None


def _commit(db: Session, user_action: str, label: str) -> None:
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        logger.warning(
            "Instrument not saved, symbol or ISIN already exists: symbol=%s",
            label,
            extra={"user_action": user_action},
            exc_info=True,
        )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=DUPLICATE_DETAIL
        ) from None


@router.get("", response_model=InstrumentListResponse)
def list_instruments(
    asset_type: AssetType | None = None, db: Session = Depends(get_db)
) -> InstrumentListResponse:
    logger.debug("Listing instruments: asset_type=%s", asset_type)
    query = select(Instrument).order_by(Instrument.symbol)
    if asset_type is not None:
        query = query.where(Instrument.asset_type == asset_type.value)
    items = list(db.scalars(query))
    logger.debug("Listed instruments: count=%d", len(items))
    return InstrumentListResponse(total=len(items), items=items)


@router.get("/{symbol:path}/prices", response_model=InstrumentPricesResponse)
def get_instrument_prices(
    symbol: str,
    limit: int = Query(default=100, ge=1, le=1000),
    db: Session = Depends(get_db),
) -> InstrumentPricesResponse:
    """Stored price history (newest first) with the last update time and
    the latest price converted to ``BASE_CURRENCY``. Forex pairs use a
    slash, e.g. ``/instruments/EUR/PLN/prices``."""
    symbol = _normalize_symbol(symbol)
    query = select(PriceHistory).where(PriceHistory.symbol == symbol)
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    instrument = db.scalar(select(Instrument).where(Instrument.symbol == symbol))
    logger.debug(
        "Fetching price history: symbol=%s limit=%d",
        instrument_label(symbol, instrument.name if instrument else None), limit,
    )
    if not total and instrument is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Instrument not found",
        )
    items = list(
        db.scalars(
            query.order_by(
                PriceHistory.timestamp.desc(), PriceHistory.fetched_at.desc()
            ).limit(limit)
        )
    )
    last_updated = db.scalar(
        select(func.max(PriceHistory.fetched_at)).where(
            PriceHistory.symbol == symbol
        )
    )
    base_currency = get_base_currency()
    latest = items[0] if items else None
    fx_rate: Decimal | None = None
    price_in_base: Decimal | None = None
    currency = (latest.currency if latest else None) or (
        instrument.currency if instrument else None
    )
    if latest is not None and currency:
        fx_rate = latest_fx_rate(db, currency, base_currency)
        if fx_rate is not None:
            price_in_base = convert_to_base(latest.price, fx_rate)
    return InstrumentPricesResponse(
        symbol=symbol,
        base_currency=base_currency,
        last_updated=last_updated,
        latest=latest,
        fx_rate=fx_rate,
        latest_price_in_base_currency=price_in_base,
        total=total,
        items=items,
    )


@router.get("/{symbol:path}", response_model=InstrumentResponse)
def get_instrument(symbol: str, db: Session = Depends(get_db)) -> Instrument:
    symbol = _normalize_symbol(symbol)
    instrument = _get_instrument(db, symbol)
    logger.debug("Fetching instrument: symbol=%s", instrument_label(symbol, instrument.name))
    return instrument


@router.post(
    "",
    response_model=InstrumentResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_instrument(
    payload: InstrumentCreate,
    db: Session = Depends(get_db),
    provider: TwelveDataProvider | PriceProviderRouter | None = Depends(get_price_provider),
) -> Instrument:
    return _create_instrument(payload, db, provider, verify_symbol=True)


@router.post(
    "/manual",
    response_model=InstrumentResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_manual_instrument(
    payload: InstrumentCreate,
    db: Session = Depends(get_db),
) -> Instrument:
    return _create_instrument(payload, db, None, verify_symbol=False)


def _create_instrument(
    payload: InstrumentCreate,
    db: Session,
    provider: TwelveDataProvider | PriceProviderRouter | None,
    *,
    verify_symbol: bool,
) -> Instrument:
    label = instrument_label(payload.symbol, payload.name)
    logger.debug("Creating instrument: symbol=%s", label)
    if db.scalar(select(Instrument.id).where(Instrument.symbol == payload.symbol)):
        logger.warning(
            "Instrument not created, symbol already exists: symbol=%s",
            label,
            extra={"user_action": "instrument.create"},
        )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=DUPLICATE_DETAIL
        )
    _ensure_isin_available(db, payload.isin, "instrument.create", label)
    provider_currency = _verify_symbol(provider, payload) if verify_symbol else None

    data = payload.model_dump()
    if provider_currency is not None:
        data["currency"] = provider_currency
    data["asset_type"] = payload.asset_type.value
    instrument = Instrument(**data)
    db.add(instrument)
    try:
        db.flush()
        ensure_fx_pairs(db, instrument_currencies(instrument))
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail=DUPLICATE_DETAIL) from None
    db.execute(
        update(PriceHistory)
        .where(PriceHistory.symbol == instrument.symbol, PriceHistory.instrument_id.is_(None))
        .values(instrument_id=instrument.id)
    )
    _commit(db, "instrument.create", label)
    db.refresh(instrument)
    logger.info(
        "Instrument created: id=%s symbol=%s",
        instrument.id,
        instrument_label(instrument.symbol, instrument.name),
        extra={"user_action": "instrument.create"},
    )
    return instrument


@router.patch("/{symbol:path}", response_model=InstrumentResponse)
def update_instrument(
    symbol: str,
    payload: InstrumentUpdate,
    db: Session = Depends(get_db),
) -> Instrument:
    symbol = _normalize_symbol(symbol)
    instrument = _get_instrument(db, symbol)
    label = instrument_label(symbol, instrument.name)
    logger.debug("Updating instrument: symbol=%s", label)
    changes = payload.model_dump(exclude_unset=True)
    if "isin" in changes:
        _ensure_isin_available(
            db, changes["isin"], "instrument.update", label, instrument.id
        )
    if "asset_type" in changes:
        changes["asset_type"] = changes["asset_type"].value
    for field, value in changes.items():
        setattr(instrument, field, value)
    try:
        ensure_fx_pairs(db, instrument_currencies(instrument))
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail=DUPLICATE_DETAIL) from None
    _commit(db, "instrument.update", instrument_label(symbol, instrument.name))
    db.refresh(instrument)
    logger.info(
        "Instrument updated: id=%s symbol=%s fields=%s",
        instrument.id,
        instrument_label(instrument.symbol, instrument.name),
        sorted(changes),
        extra={"user_action": "instrument.update"},
    )
    return instrument


@router.delete("/{symbol:path}", status_code=status.HTTP_204_NO_CONTENT)
def delete_instrument(symbol: str, db: Session = Depends(get_db)) -> Response:
    symbol = _normalize_symbol(symbol)
    instrument = _get_instrument(db, symbol)
    label = instrument_label(symbol, instrument.name)
    logger.debug("Deleting instrument: symbol=%s", label)
    price_count = db.scalar(
        select(func.count())
        .select_from(PriceObservation)
        .where(PriceObservation.symbol == instrument.symbol)
    ) or db.scalar(
        select(func.count())
        .select_from(PriceHistory)
        .where(PriceHistory.symbol == instrument.symbol)
    )
    if price_count:
        logger.warning(
            "Instrument not deleted, price history exists: id=%s symbol=%s",
            instrument.id,
            label,
            extra={"user_action": "instrument.delete"},
        )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=PRICE_HISTORY_DETAIL,
        )

    instrument_id = instrument.id
    db.delete(instrument)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        logger.warning(
            "Instrument not deleted, price history exists: id=%s symbol=%s",
            instrument_id,
            label,
            extra={"user_action": "instrument.delete"},
            exc_info=True,
        )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=PRICE_HISTORY_DETAIL,
        ) from None
    logger.info(
        "Instrument deleted: id=%s symbol=%s",
        instrument_id,
        label,
        extra={"user_action": "instrument.delete"},
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
