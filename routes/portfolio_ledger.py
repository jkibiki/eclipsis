from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError

from models import PortfolioAnnualTax, PortfolioCashFlow, PortfolioLedgerEvent, get_db
from schemas import (
    LedgerCashFlowCreate,
    LedgerCashFlowListResponse,
    LedgerCashFlowResponse,
    LedgerEventCreate,
    LedgerEventListResponse,
    LedgerEventResponse,
    LedgerSummaryResponse,
    AnnualTaxCreate,
    AnnualTaxResponse,
    AnnualTaxListResponse,
    PortfolioPerformanceResponse,
)
from services.fx_reports import WeeklyResultsReport, ledger_weekly_results
from logging_config import get_logger
from services.portfolio_ledger import append_events, summarize_ledger
from services.portfolio_performance import add_cash_flow, portfolio_performance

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


@router.get("/summary", response_model=LedgerSummaryResponse)
def get_ledger_summary(
    broker: str | None = None,
    account_type: Literal["STANDARD", "IKE"] | None = None,
    db: Session = Depends(get_db),
) -> LedgerSummaryResponse:
    return summarize_ledger(_ordered_events(db, broker=broker, account_type=account_type))


@router.get("/results", response_model=WeeklyResultsReport)
def get_ledger_weekly_results(db: Session = Depends(get_db)) -> WeeklyResultsReport:
    return ledger_weekly_results(db)


@router.post("/cash-flows", response_model=LedgerCashFlowResponse, status_code=201)
def create_ledger_cash_flow(
    payload: LedgerCashFlowCreate, db: Session = Depends(get_db),
) -> PortfolioCashFlow:
    flow = add_cash_flow(db, payload)
    db.commit()
    db.refresh(flow)
    logger.info(
        "Ledger cash flow recorded: id=%s direction=%s broker=%s account_type=%s",
        flow.id, flow.direction, flow.broker, flow.account_type,
    )
    return flow


@router.get("/cash-flows", response_model=LedgerCashFlowListResponse)
def list_ledger_cash_flows(db: Session = Depends(get_db)) -> LedgerCashFlowListResponse:
    items = list(db.scalars(select(PortfolioCashFlow).order_by(
        PortfolioCashFlow.occurred_at, PortfolioCashFlow.id,
    )))
    return LedgerCashFlowListResponse(total=len(items), items=items)


@router.get("/performance", response_model=PortfolioPerformanceResponse)
def get_portfolio_performance(db: Session = Depends(get_db)) -> PortfolioPerformanceResponse:
    return portfolio_performance(db)
