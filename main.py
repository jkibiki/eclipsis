from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from sqlalchemy import text

from logging_config import RequestContextMiddleware, configure_logging
from models import engine
from prices.scheduler import start_scheduler
from prices.service import close_price_provider
from routes.instruments import router as instruments_router
from routes.logs import router as logs_router
from routes.portfolio import router as portfolio_router
from routes.portfolio_ledger import router as portfolio_ledger_router
from routes.prices import router as prices_router
from routes.transactions import router as transactions_router
from routes.watchlist import router as watchlist_router


configure_logging()


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    scheduler = start_scheduler()
    try:
        yield
    finally:
        if scheduler is not None:
            scheduler.shutdown(wait=False)
        close_price_provider()


app = FastAPI(
    title="Eclipsis API",
    version="0.1.0",
    lifespan=lifespan,
)
app.include_router(portfolio_router)
app.include_router(portfolio_ledger_router)
app.include_router(instruments_router)
app.include_router(transactions_router)
app.include_router(prices_router)
app.include_router(logs_router)
app.include_router(watchlist_router)
app.add_middleware(RequestContextMiddleware)


@app.get("/health")
def health():
    return {
        "status": "ok",
        "service": "eclipsis-api",
    }


@app.get("/db-check")
def db_check():
    with engine.connect() as connection:
        database_name = connection.execute(
            text("SELECT current_database()")
        ).scalar_one()

    return {
        "status": "ok",
        "database": database_name,
    }