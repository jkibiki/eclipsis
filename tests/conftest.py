import os
import sqlite3
from collections.abc import Generator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, make_url
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

# Tests always use development logging (console only), even if the local
# .env enables production logging; nothing is written to the real database
# or to logs/eclipsis.log. Must be set before main is imported.
os.environ["ENVIRONMENT"] = "development"
os.environ["LOG_TO_DB"] = "false"
os.environ["LOG_FILE"] = ""
# Never call the real Twelve Data API or start the scheduler from tests.
os.environ["TWELVE_DATA_API_KEY"] = ""
os.environ["NBP_ENABLED"] = "false"
os.environ["YFINANCE_ENABLED"] = "false"
os.environ["STOOQ_ENABLED"] = "false"
os.environ["PRICE_SCHEDULER_ENABLED"] = "false"
os.environ["PRICE_STARTUP_REFRESH_ENABLED"] = "false"
os.environ["BASE_CURRENCY"] = "PLN"
# The Gemini daily counter needs the real database; tests opt in with their own limiter.
os.environ["GEMINI_API_DAILY_LIMIT"] = "0"

from main import app  # noqa: E402
from models import Base, get_db  # noqa: E402


# Tests default to an isolated in-memory SQLite database. Set
# TEST_DATABASE_URL to run them against a dedicated PostgreSQL test database
# instead; every table in it is dropped and recreated for each test.
TEST_DATABASE_URL = os.getenv("TEST_DATABASE_URL")

if TEST_DATABASE_URL:
    test_database_name = make_url(TEST_DATABASE_URL).database or ""
    if "test" not in test_database_name.lower():
        raise RuntimeError(
            "TEST_DATABASE_URL must point to a dedicated database whose name "
            "contains 'test'; tests drop and recreate all tables."
        )
    engine = create_engine(TEST_DATABASE_URL)
else:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def enable_sqlite_foreign_keys(
        dbapi_connection: sqlite3.Connection, connection_record: object
    ) -> None:
        del connection_record
        dbapi_connection.execute("PRAGMA foreign_keys=ON")


TestingSessionLocal = sessionmaker(
    autocommit=False, autoflush=False, bind=engine
)


@pytest.fixture(autouse=True)
def reset_database(monkeypatch) -> Generator[None, None, None]:
    monkeypatch.setattr(
        "services.llm.usage_ledger._default_session_factory", lambda: TestingSessionLocal,
    )
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    yield


@pytest.fixture
def session_factory() -> sessionmaker[Session]:
    return TestingSessionLocal


@pytest.fixture
def db() -> Generator[Session, None, None]:
    session = TestingSessionLocal()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture
def client() -> Generator[TestClient, None, None]:
    def override_get_db() -> Generator[Session, None, None]:
        session = TestingSessionLocal()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()
