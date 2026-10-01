from fastapi import FastAPI
from sqlalchemy import text

from models import engine
from routes.portfolio import router as portfolio_router


app = FastAPI(
    title="Eclipsis API",
    version="0.1.0",
)
app.include_router(portfolio_router)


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