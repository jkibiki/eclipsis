from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from models import Portfolio, Transaction, get_db
from schemas import (
    TransactionCreate,
    TransactionListResponse,
    TransactionResponse,
    TransactionType,
    TransactionUpdate,
)

router = APIRouter(prefix="/transactions", tags=["transactions"])

CENT = Decimal("0.01")
# Upper bounds derived from the Numeric column definitions in models.py.
MAX_TOTAL = Decimal("10") ** 16  # Numeric(18, 2)
MAX_QUANTITY = Decimal("10") ** 9  # Numeric(15, 6)


def _get_transaction(db: Session, transaction_id: int) -> Transaction:
    transaction = db.get(Transaction, transaction_id)
    if transaction is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Transaction not found",
        )
    return transaction


# Early errors raise without explicit rollback: get_db closes the session,
# which rolls back and releases the row lock.
def _unprocessable(detail: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=detail
    )


@router.get("", response_model=TransactionListResponse)
def list_transactions(
    symbol: str | None = None,
    transaction_type: TransactionType | None = None,
    db: Session = Depends(get_db),
) -> TransactionListResponse:
    query = select(Transaction).order_by(Transaction.date, Transaction.id)
    if symbol is not None:
        query = query.where(Transaction.symbol == symbol.strip().upper())
    if transaction_type is not None:
        query = query.where(Transaction.transaction_type == transaction_type.value)
    items = list(db.scalars(query))
    return TransactionListResponse(total=len(items), items=items)


@router.get("/{transaction_id}", response_model=TransactionResponse)
def get_transaction(
    transaction_id: int, db: Session = Depends(get_db)
) -> Transaction:
    return _get_transaction(db, transaction_id)


@router.post(
    "",
    response_model=TransactionResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_transaction(
    payload: TransactionCreate, db: Session = Depends(get_db)
) -> Transaction:
    # Lock the holding row so concurrent BUY/SELL requests cannot oversell
    # or compute the average price from stale data (no-op on SQLite).
    holding = db.scalar(
        select(Portfolio)
        .where(Portfolio.symbol == payload.symbol)
        .with_for_update()
    )
    if holding is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Portfolio holding not found",
        )

    currency = payload.currency or holding.currency
    if currency != holding.currency:
        raise _unprocessable(
            "Transaction currency must match the holding currency "
            f"({holding.currency})"
        )

    total = (payload.quantity * payload.price).quantize(CENT, ROUND_HALF_UP)
    if total >= MAX_TOTAL:
        raise _unprocessable("Transaction total is too large")

    current_quantity = Decimal(holding.quantity)
    current_price = Decimal(holding.avg_purchase_price)
    if payload.transaction_type is TransactionType.BUY:
        new_quantity = current_quantity + payload.quantity
        if new_quantity >= MAX_QUANTITY:
            raise _unprocessable("Resulting holding quantity is too large")
        holding.avg_purchase_price = (
            (current_quantity * current_price + payload.quantity * payload.price)
            / new_quantity
        ).quantize(CENT, ROUND_HALF_UP)
        holding.quantity = new_quantity
    elif payload.transaction_type is TransactionType.SELL:
        if payload.quantity > current_quantity:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Cannot sell more than the current holding quantity",
            )
        # Average cost basis is unchanged by a sale.
        holding.quantity = current_quantity - payload.quantity

    transaction = Transaction(
        portfolio_id=holding.id,
        symbol=holding.symbol,
        transaction_type=payload.transaction_type.value,
        quantity=payload.quantity,
        price=payload.price,
        total=total,
        currency=currency,
        date=payload.date
        or datetime.now(timezone.utc).replace(tzinfo=None),
        notes=payload.notes,
    )
    db.add(transaction)
    # Holding update and ledger entry are committed atomically.
    db.commit()
    db.refresh(transaction)
    return transaction


@router.patch("/{transaction_id}", response_model=TransactionResponse)
def update_transaction(
    transaction_id: int,
    payload: TransactionUpdate,
    db: Session = Depends(get_db),
) -> Transaction:
    transaction = _get_transaction(db, transaction_id)
    transaction.notes = payload.notes
    db.commit()
    db.refresh(transaction)
    return transaction
