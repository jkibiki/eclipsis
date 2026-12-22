from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError

from models import PortfolioAnnualTax, PortfolioLedgerEvent, get_db
from schemas import (
    LedgerEventCreate,
    LedgerEventListResponse,
    LedgerEventResponse,
    LedgerSummaryResponse,
    AnnualTaxCreate,
    AnnualTaxResponse,
    AnnualTaxListResponse,
    PortfolioPerformanceResponse,
    XtbLedgerImportRequest,
    XtbLedgerImportResponse,
)
from services.fx_reports import (
    CurrencyReport, WeeklyResultsReport, currency_exposure, fx_impact,
    ledger_weekly_results,
)
from logging_config import get_logger
from services.portfolio_ledger import append_events, summarize_ledger
from services.portfolio_performance import portfolio_performance
from services.xtb_import import load_xtb_events

router = APIRouter(prefix="/portfolio-ledger", tags=["portfolio-ledger-v2"])
logger = get_logger("routes.portfolio_ledger")


@router.post("/annual-taxes", response_model=AnnualTaxResponse, status_code=201)
def create_annual_tax(payload: AnnualTaxCreate, db: Session = Depends(get_db)):
    tax = PortfolioAnnualTax(**payload.model_dump(), currency="PLN")
    db.add(tax)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        if db.get(PortfolioAnnualTax, payload.tax_year) is None:
            raise
        logger.warning("Annual tax already recorded: year=%s", payload.tax_year)
        raise HTTPException(status_code=409, detail="Tax already recorded for this year") from exc
    db.refresh(tax)
    logger.info("Annual tax recorded: year=%s amount=%s", tax.tax_year, tax.amount)
    return tax


@router.get("/annual-taxes", response_model=AnnualTaxListResponse)
def list_annual_taxes(db: Session = Depends(get_db)):
    items = list(db.scalars(select(PortfolioAnnualTax).order_by(PortfolioAnnualTax.tax_year)))
    return AnnualTaxListResponse(total=len(items), items=items)


def _ordered_events(
    db: Session, symbol: str | None = None, broker: str | None = None,
    account_type: str | None = None,
) -> list[PortfolioLedgerEvent]:
    query = select(PortfolioLedgerEvent).order_by(
        PortfolioLedgerEvent.occurred_at, PortfolioLedgerEvent.id
    )
    if symbol is not None:
        query = query.where(PortfolioLedgerEvent.symbol == symbol.strip().upper())
    if broker is not None:
        query = query.where(PortfolioLedgerEvent.broker == broker.strip().upper())
    if account_type is not None:
        query = query.where(PortfolioLedgerEvent.account_type == account_type)
    return list(db.scalars(query))


@router.get("/events", response_model=LedgerEventListResponse)
def list_ledger_events(
    symbol: str | None = None, broker: str | None = None,
    account_type: Literal["STANDARD", "IKE"] | None = None,
    db: Session = Depends(get_db),
) -> LedgerEventListResponse:
    items = _ordered_events(db, symbol, broker, account_type)
    return LedgerEventListResponse(total=len(items), items=items)


@router.post(
    "/events",
    response_model=LedgerEventResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_ledger_event(
    payload: LedgerEventCreate, db: Session = Depends(get_db)
) -> PortfolioLedgerEvent:
    try:
        event = append_events(db, [payload])[0]
    except ValueError as exc:
        db.rollback()
        logger.warning("Ledger event rejected: %s", exc)
        raise HTTPException(
            status_code=409 if "oversells" in str(exc) else 422, detail=str(exc)
        ) from exc

    db.commit()
    db.refresh(event)
    logger.info("Ledger event created: id=%s symbol=%s", event.id, event.symbol)
    return event


def _process_xtb_import(
    payload: XtbLedgerImportRequest, db: Session, *, commit: bool,
) -> XtbLedgerImportResponse:
    try:
        result = load_xtb_events(db, payload.events, commit=commit)
    except ValueError as exc:
        db.rollback()
        logger.warning("XTB ledger import rejected: %s", exc)
        raise HTTPException(
            status_code=409 if "oversells" in str(exc) else 422, detail=str(exc)
        ) from exc
    return XtbLedgerImportResponse(**result.__dict__)


@router.post("/xtb-import/preview", response_model=XtbLedgerImportResponse)
def preview_xtb_ledger_import(
    payload: XtbLedgerImportRequest, db: Session = Depends(get_db),
) -> XtbLedgerImportResponse:
    return _process_xtb_import(payload, db, commit=False)


@router.post("/xtb-import", response_model=XtbLedgerImportResponse)
def commit_xtb_ledger_import(
    payload: XtbLedgerImportRequest, db: Session = Depends(get_db),
) -> XtbLedgerImportResponse:
    return _process_xtb_import(payload, db, commit=True)


@router.get("/summary", response_model=LedgerSummaryResponse)
def get_ledger_summary(
    broker: str | None = None,
    account_type: Literal["STANDARD", "IKE"] | None = None,
    db: Session = Depends(get_db),
) -> LedgerSummaryResponse:
    return summarize_ledger(_ordered_events(db, broker=broker, account_type=account_type))


@router.get("/fx-impact", response_model=CurrencyReport)
def get_ledger_fx_impact(db: Session = Depends(get_db)) -> CurrencyReport:
    return fx_impact(db)


@router.get("/currency-exposure", response_model=CurrencyReport)
def get_ledger_currency_exposure(db: Session = Depends(get_db)) -> CurrencyReport:
    return currency_exposure(db)


@router.get("/results", response_model=WeeklyResultsReport)
def get_ledger_weekly_results(db: Session = Depends(get_db)) -> WeeklyResultsReport:
    return ledger_weekly_results(db)


@router.get("/performance", response_model=PortfolioPerformanceResponse)
def get_portfolio_performance(db: Session = Depends(get_db)) -> PortfolioPerformanceResponse:
    return portfolio_performance(db)
