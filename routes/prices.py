from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from logging_config import get_logger
from models import get_db
from prices.providers import ProviderConfigurationError, TwelveDataProvider
from prices.router import PriceProviderRouter
from prices.service import (
    RefreshInProgressError,
    RefreshSummary,
    get_base_currency,
    get_price_provider,
    refresh_prices,
)
from schemas import PriceRefreshResponse

router = APIRouter(prefix="/prices", tags=["prices"])
logger = get_logger("routes.prices")

NOT_CONFIGURED_DETAIL = "Price providers are disabled; set TWELVE_DATA_API_KEY or enable YFINANCE_ENABLED/STOOQ_ENABLED"


@router.post("/refresh", response_model=PriceRefreshResponse)
def refresh(
    db: Session = Depends(get_db),
    provider: TwelveDataProvider | PriceProviderRouter | None = Depends(get_price_provider),
) -> RefreshSummary:
    """Fetch the latest daily price of every portfolio and watchlist symbol
    (plus FX rates to the base currency). Partial failures are reported in
    ``failed``; requests are throttled separately for each provider."""
    if provider is None:
        logger.warning(
            "Price refresh rejected: provider not configured",
            extra={"user_action": "prices.refresh"},
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=NOT_CONFIGURED_DETAIL,
        )
    try:
        return refresh_prices(db, provider, get_base_currency())
    except RefreshInProgressError:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A price refresh is already running",
        ) from None
    except ProviderConfigurationError as exc:
        logger.error(
            "Price refresh failed: %s", exc, extra={"user_action": "prices.refresh"}
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Twelve Data rejected the request; check TWELVE_DATA_API_KEY",
        ) from None
