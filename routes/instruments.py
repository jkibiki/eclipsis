from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from logging_config import get_logger
from models import Instrument, PriceObservation, get_db
from schemas import (
    AssetType,
    InstrumentCreate,
    InstrumentListResponse,
    InstrumentResponse,
    InstrumentUpdate,
)

router = APIRouter(prefix="/instruments", tags=["instruments"])
logger = get_logger("routes.instruments")

DUPLICATE_DETAIL = "Instrument symbol or ISIN already exists"
PRICE_HISTORY_DETAIL = "Instrument cannot be deleted while price history exists"


def _get_instrument(db: Session, symbol: str) -> Instrument:
    instrument = db.scalar(
        select(Instrument).where(Instrument.symbol == symbol.strip().upper())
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
    instrument_id: int | None = None,
) -> None:
    if isin is None:
        return
    query = select(Instrument.id).where(Instrument.isin == isin)
    if instrument_id is not None:
        query = query.where(Instrument.id != instrument_id)
    if db.scalar(query) is not None:
        logger.warning(
            "Instrument rejected, ISIN already exists: isin=%s",
            isin,
            extra={"user_action": user_action},
        )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=DUPLICATE_DETAIL
        )


def _commit(db: Session, user_action: str) -> None:
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        logger.warning(
            "Instrument not saved, symbol or ISIN already exists",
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


@router.get("/{symbol}", response_model=InstrumentResponse)
def get_instrument(symbol: str, db: Session = Depends(get_db)) -> Instrument:
    logger.debug("Fetching instrument: symbol=%s", symbol)
    return _get_instrument(db, symbol)


@router.post(
    "",
    response_model=InstrumentResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_instrument(
    payload: InstrumentCreate, db: Session = Depends(get_db)
) -> Instrument:
    logger.debug("Creating instrument: symbol=%s", payload.symbol)
    if db.scalar(select(Instrument.id).where(Instrument.symbol == payload.symbol)):
        logger.warning(
            "Instrument not created, symbol already exists: symbol=%s",
            payload.symbol,
            extra={"user_action": "instrument.create"},
        )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=DUPLICATE_DETAIL
        )
    _ensure_isin_available(db, payload.isin, "instrument.create")

    data = payload.model_dump()
    data["asset_type"] = payload.asset_type.value
    instrument = Instrument(**data)
    db.add(instrument)
    _commit(db, "instrument.create")
    db.refresh(instrument)
    logger.info(
        "Instrument created: id=%s symbol=%s",
        instrument.id,
        instrument.symbol,
        extra={"user_action": "instrument.create"},
    )
    return instrument


@router.patch("/{symbol}", response_model=InstrumentResponse)
def update_instrument(
    symbol: str,
    payload: InstrumentUpdate,
    db: Session = Depends(get_db),
) -> Instrument:
    logger.debug("Updating instrument: symbol=%s", symbol)
    instrument = _get_instrument(db, symbol)
    changes = payload.model_dump(exclude_unset=True)
    if "isin" in changes:
        _ensure_isin_available(
            db, changes["isin"], "instrument.update", instrument.id
        )
    if "asset_type" in changes:
        changes["asset_type"] = changes["asset_type"].value
    for field, value in changes.items():
        setattr(instrument, field, value)
    _commit(db, "instrument.update")
    db.refresh(instrument)
    logger.info(
        "Instrument updated: id=%s symbol=%s fields=%s",
        instrument.id,
        instrument.symbol,
        sorted(changes),
        extra={"user_action": "instrument.update"},
    )
    return instrument


@router.delete("/{symbol}", status_code=status.HTTP_204_NO_CONTENT)
def delete_instrument(symbol: str, db: Session = Depends(get_db)) -> Response:
    logger.debug("Deleting instrument: symbol=%s", symbol)
    instrument = _get_instrument(db, symbol)
    price_count = db.scalar(
        select(func.count())
        .select_from(PriceObservation)
        .where(PriceObservation.symbol == instrument.symbol)
    )
    if price_count:
        logger.warning(
            "Instrument not deleted, price history exists: id=%s symbol=%s",
            instrument.id,
            instrument.symbol,
            extra={"user_action": "instrument.delete"},
        )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=PRICE_HISTORY_DETAIL,
        )

    instrument_id, instrument_symbol = instrument.id, instrument.symbol
    db.delete(instrument)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        logger.warning(
            "Instrument not deleted, price history exists: id=%s symbol=%s",
            instrument_id,
            instrument_symbol,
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
        instrument_symbol,
        extra={"user_action": "instrument.delete"},
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
