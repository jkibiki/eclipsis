from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from models import Instrument, PriceObservation, get_db
from schemas import (
    AssetType,
    InstrumentCreate,
    InstrumentListResponse,
    InstrumentResponse,
    InstrumentUpdate,
)

router = APIRouter(prefix="/instruments", tags=["instruments"])

DUPLICATE_DETAIL = "Instrument symbol or ISIN already exists"
PRICE_HISTORY_DETAIL = "Instrument cannot be deleted while price history exists"


def _get_instrument(db: Session, symbol: str) -> Instrument:
    instrument = db.scalar(
        select(Instrument).where(Instrument.symbol == symbol.strip().upper())
    )
    if instrument is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Instrument not found",
        )
    return instrument


def _ensure_isin_available(
    db: Session, isin: str | None, instrument_id: int | None = None
) -> None:
    if isin is None:
        return
    query = select(Instrument.id).where(Instrument.isin == isin)
    if instrument_id is not None:
        query = query.where(Instrument.id != instrument_id)
    if db.scalar(query) is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=DUPLICATE_DETAIL
        )


def _commit(db: Session) -> None:
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=DUPLICATE_DETAIL
        ) from None


@router.get("", response_model=InstrumentListResponse)
def list_instruments(
    asset_type: AssetType | None = None, db: Session = Depends(get_db)
) -> InstrumentListResponse:
    query = select(Instrument).order_by(Instrument.symbol)
    if asset_type is not None:
        query = query.where(Instrument.asset_type == asset_type.value)
    items = list(db.scalars(query))
    return InstrumentListResponse(total=len(items), items=items)


@router.get("/{symbol}", response_model=InstrumentResponse)
def get_instrument(symbol: str, db: Session = Depends(get_db)) -> Instrument:
    return _get_instrument(db, symbol)


@router.post(
    "",
    response_model=InstrumentResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_instrument(
    payload: InstrumentCreate, db: Session = Depends(get_db)
) -> Instrument:
    if db.scalar(select(Instrument.id).where(Instrument.symbol == payload.symbol)):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=DUPLICATE_DETAIL
        )
    _ensure_isin_available(db, payload.isin)

    data = payload.model_dump()
    data["asset_type"] = payload.asset_type.value
    instrument = Instrument(**data)
    db.add(instrument)
    _commit(db)
    db.refresh(instrument)
    return instrument


@router.patch("/{symbol}", response_model=InstrumentResponse)
def update_instrument(
    symbol: str,
    payload: InstrumentUpdate,
    db: Session = Depends(get_db),
) -> Instrument:
    instrument = _get_instrument(db, symbol)
    changes = payload.model_dump(exclude_unset=True)
    if "isin" in changes:
        _ensure_isin_available(db, changes["isin"], instrument.id)
    if "asset_type" in changes:
        changes["asset_type"] = changes["asset_type"].value
    for field, value in changes.items():
        setattr(instrument, field, value)
    _commit(db)
    db.refresh(instrument)
    return instrument


@router.delete("/{symbol}", status_code=status.HTTP_204_NO_CONTENT)
def delete_instrument(symbol: str, db: Session = Depends(get_db)) -> Response:
    instrument = _get_instrument(db, symbol)
    price_count = db.scalar(
        select(func.count())
        .select_from(PriceObservation)
        .where(PriceObservation.symbol == instrument.symbol)
    )
    if price_count:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=PRICE_HISTORY_DETAIL,
        )

    db.delete(instrument)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=PRICE_HISTORY_DETAIL,
        ) from None
    return Response(status_code=status.HTTP_204_NO_CONTENT)
