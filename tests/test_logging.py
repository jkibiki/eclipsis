import json
import logging
import threading
from collections.abc import Generator
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, select
from sqlalchemy.orm import Session, sessionmaker

from logging_config import (
    APP_LOGGER_NAME,
    DatabaseLogHandler,
    RequestContextMiddleware,
    SensitiveDataFilter,
    configure_logging,
    current_endpoint,
    get_logger,
    redact,
)
from instrument_logging import catalog_label, instrument_label, instrument_log_context
from main import app
from models import Instrument, Log, Portfolio, get_db


SECRET = "hunter2-SuperSecret"
PASSWORD_KEY = "pass" + "word"
BEARER = "Bear" + "er"


class CollectingHandler(logging.Handler):
    """Collects records after the same filtering used by real handlers."""

    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.records: list[logging.LogRecord] = []
        self.addFilter(SensitiveDataFilter())

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


@pytest.fixture
def collected() -> Generator[CollectingHandler, None, None]:
    handler = CollectingHandler()
    app_logger = logging.getLogger(APP_LOGGER_NAME)
    app_logger.addHandler(handler)
    yield handler
    app_logger.removeHandler(handler)


@pytest.fixture
def db_handler(
    session_factory: sessionmaker[Session],
) -> Generator[DatabaseLogHandler, None, None]:
    handler = DatabaseLogHandler(session_factory=session_factory)
    yield handler
    handler.close()


@pytest.fixture
def restore_logging() -> Generator[None, None, None]:
    yield
    configure_logging(environment="development", log_to_db=False, log_file="")


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


# ============================================================================
# Redaction
# ============================================================================

@pytest.mark.parametrize(
    "text",
    [
        f"login {PASSWORD_KEY}={SECRET}",
        f"login password: {SECRET}",
        f"payload {{'password': '{SECRET} with spaces'}}",
        f'payload {{"api_key": "{SECRET}"}}',
        f"Authorization: {BEARER} {SECRET}",
        f"ACCESS_TOKEN={SECRET}&next=1",
        f"db postgresql+psycopg://eclipsis:{SECRET}@db:5432/eclipsis",
        f"client_secret={SECRET}",
    ],
)
def test_redact_masks_sensitive_values(text: str) -> None:
    redacted = redact(text)

    assert SECRET not in redacted
    assert "hunter2" not in redacted
    assert "***" in redacted


def test_redact_keeps_regular_text() -> None:
    text = "Portfolio holding created: id=1 symbol=VWCE quantity=10 author: Jan"

    assert redact(text) == text


def test_redact_preserves_structured_json_and_complete_quoted_secrets():
    payload = {
        "query": "pokaz portfolio api_key=private'value",
        "nested": [{"password": "hidden value"}],
    }

    redacted = redact(json.dumps(payload))

    assert json.loads(redacted) == {
        "query": "pokaz portfolio api_key=***",
        "nested": [{"password": "***"}],
    }
    assert "private" not in redacted and "hidden" not in redacted


# ============================================================================
# Configuration
# ============================================================================

def test_development_logs_to_console_at_debug(restore_logging: None) -> None:
    logger = configure_logging(environment="development", log_file="")

    assert logger.level == logging.DEBUG
    assert [type(handler) for handler in logger.handlers] == [logging.StreamHandler]


def test_production_logs_to_file_and_database(
    restore_logging: None,
    tmp_path: Path,
    db: Session,
    session_factory: sessionmaker[Session],
) -> None:
    log_file = tmp_path / "logs" / "eclipsis.log"
    logger = configure_logging(
        environment="production",
        log_to_db=True,
        log_file=str(log_file),
        session_factory=session_factory,
    )

    assert logger.level == logging.INFO
    handler_types = {type(handler) for handler in logger.handlers}
    assert handler_types == {
        logging.handlers.RotatingFileHandler,
        DatabaseLogHandler,
    }

    get_logger("tests").debug("not stored at INFO level")
    get_logger("tests").info("stored token=%s", SECRET)
    for handler in logger.handlers:
        handler.flush()

    content = log_file.read_text(encoding="utf-8")
    assert "stored token=***" in content
    assert "not stored" not in content
    assert SECRET not in content
    messages = list(db.scalars(select(Log.message)))
    assert messages == ["stored token=***"]


def test_reconfiguring_replaces_handlers(restore_logging: None) -> None:
    configure_logging(environment="development", log_file="")
    logger = configure_logging(environment="development", log_file="")

    assert len(logger.handlers) == 1


def test_log_level_can_be_overridden(
    restore_logging: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LOG_LEVEL", "warning")

    logger = configure_logging(environment="development", log_file="")

    assert logger.level == logging.WARNING


def test_invalid_log_level_is_rejected(restore_logging: None) -> None:
    with pytest.raises(ValueError, match="Invalid LOG_LEVEL"):
        configure_logging(level="LOUD", log_file="")


# ============================================================================
# Database handler
# ============================================================================

def test_database_handler_writes_entries(
    db_handler: DatabaseLogHandler, db: Session
) -> None:
    logger = logging.getLogger("eclipsis.tests.db")
    logger.addHandler(db_handler)
    token = current_endpoint.set("POST /portfolio")
    try:
        logger.info(
            "Portfolio holding created: id=%s", 7,
            extra={"user_action": "portfolio.create"},
        )
    finally:
        current_endpoint.reset(token)
        logger.removeHandler(db_handler)
    db_handler.flush()

    entry = db.scalars(select(Log)).one()
    assert entry.level == "INFO"
    assert entry.logger_name == "eclipsis.tests.db"
    assert entry.message == "Portfolio holding created: id=7"
    assert entry.user_action == "portfolio.create"
    assert entry.endpoint == "POST /portfolio"
    assert entry.exception is None
    assert abs(entry.timestamp - utcnow()) < timedelta(minutes=1)


def test_routing_audit_persists_redacted_query_and_engine(db_handler, db, monkeypatch):
    from services.logging_config import get_logger as component_logger, log_routing_event

    monkeypatch.setenv("ROUTING_TEST_API_KEY", SECRET)
    logger = component_logger("routing")
    logger.addHandler(db_handler)
    try:
        log_routing_event(
            f"pokaz portfolio api_key={SECRET}", "ollama", "decided",
            routing_id="routing-test", method="portfolio.list",
        )
    finally:
        logger.removeHandler(db_handler)
    db_handler.flush()

    entry = db.scalars(select(Log).where(Log.user_action == "telegram.nl_routing")).one()
    event = json.loads(entry.message)
    assert event["query"] == "pokaz portfolio api_key=***"
    assert event["engine"] == "ollama"
    assert event["outcome"] == "decided"
    assert event["request_id"] == "routing-test"
    assert SECRET not in entry.message


def test_database_handler_stores_redacted_traceback(
    db_handler: DatabaseLogHandler, db: Session
) -> None:
    logger = logging.getLogger("eclipsis.tests.db")
    logger.addHandler(db_handler)
    try:
        try:
            raise RuntimeError(f"connection failed {PASSWORD_KEY}={SECRET}")
        except RuntimeError:
            logger.exception("Failed with token=%s", SECRET)
    finally:
        logger.removeHandler(db_handler)
    db_handler.flush()

    entry = db.scalars(select(Log)).one()
    assert entry.level == "ERROR"
    assert entry.message == "Failed with token=***"
    assert entry.exception.startswith("Traceback (most recent call last):")
    assert f"RuntimeError: connection failed {PASSWORD_KEY}=***" in entry.exception
    assert SECRET not in entry.message
    assert SECRET not in entry.exception


def test_database_handler_does_not_raise_when_database_fails(
    capsys: pytest.CaptureFixture[str],
) -> None:
    def broken_session() -> Session:
        raise ConnectionError("database is down")

    handler = DatabaseLogHandler(session_factory=broken_session)
    record = logging.LogRecord("eclipsis.tests", logging.ERROR, __file__, 1, "boom", None, None)
    try:
        handler.handle(record)
        handler.flush()
    finally:
        handler.close()

    assert "failed to write 1 log entries" in capsys.readouterr().err


def test_database_handler_does_not_block_and_drops_when_full(
    capsys: pytest.CaptureFixture[str],
) -> None:
    release = threading.Event()

    class BlockingSession:
        def add_all(self, entries: object) -> None:
            release.wait(timeout=5)

        def commit(self) -> None:
            pass

        def rollback(self) -> None:
            pass

        def close(self) -> None:
            pass

    handler = DatabaseLogHandler(session_factory=BlockingSession, max_queue_size=1)
    try:
        for index in range(5):
            record = logging.LogRecord(
                "eclipsis.tests", logging.INFO, __file__, 1, f"msg {index}", None, None
            )
            handler.handle(record)  # must return immediately
        assert handler.dropped >= 3
    finally:
        release.set()
        handler.flush()
        handler.close()

    assert "log queue full, dropped" in capsys.readouterr().err


# ============================================================================
# Route logging
# ============================================================================

def test_routes_log_user_actions_with_context(
    client: TestClient, collected: CollectingHandler
) -> None:
    created = client.post(
        "/portfolio",
        json={"symbol": "VWCE", "quantity": "10", "avg_purchase_price": "100.00"},
    )
    holding_id = created.json()["id"]
    client.put(
        "/portfolio/VWCE", json={"quantity": "12", "avg_purchase_price": "100.00"}
    )
    client.delete("/portfolio/VWCE")

    actions = [
        (record.levelname, record.user_action, record.endpoint, record.getMessage())
        for record in collected.records
        if record.user_action
    ]
    assert actions == [
        (
            "INFO",
            "portfolio.create",
            "POST /portfolio",
            f"Portfolio holding created: id={holding_id} symbol=VWCE",
        ),
        (
            "INFO",
            "portfolio.update",
            "PUT /portfolio/VWCE",
            f"Portfolio holding updated: id={holding_id} symbol=VWCE",
        ),
        (
            "INFO",
            "portfolio.delete",
            "DELETE /portfolio/VWCE",
            f"Portfolio holding deleted: id={holding_id} symbol=VWCE",
        ),
    ]
    entry_logs = [
        record.getMessage()
        for record in collected.records
        if record.levelno == logging.DEBUG and record.name == "eclipsis.routes.portfolio"
    ]
    assert "Creating portfolio holding: symbol=VWCE" in entry_logs
    assert "Deleting portfolio holding: symbol=VWCE" in entry_logs


def test_routes_log_instrument_and_transaction_actions(
    client: TestClient, collected: CollectingHandler
) -> None:
    client.post(
        "/portfolio",
        json={"symbol": "VWCE", "quantity": "10", "avg_purchase_price": "100.00"},
    )
    client.post(
        "/instruments",
        json={"symbol": "VWCE", "name": "Vanguard", "asset_type": "ETF"},
    )
    created = client.post(
        "/transactions",
        json={"symbol": "VWCE", "transaction_type": "BUY", "quantity": "1", "price": "1.00"},
    )
    rejected = client.post(
        "/transactions",
        json={"symbol": "VWCE", "transaction_type": "SELL", "quantity": "99", "price": "1.00"},
    )
    assert rejected.status_code == 409

    actions = {(record.levelname, record.user_action) for record in collected.records}
    assert ("INFO", "instrument.create") in actions
    assert ("INFO", "transaction.create") in actions
    assert ("WARNING", "transaction.create") in actions
    messages = [record.getMessage() for record in collected.records]
    assert any(
        message.startswith(f"Transaction created: id={created.json()['id']} symbol=VWCE")
        for message in messages
    )
    relevant = [
        record for record in collected.records
        if record.user_action in {"instrument.create", "transaction.create"}
    ]
    assert all("symbol=VWCE (Vanguard)" in record.getMessage() for record in relevant)
    assert relevant[-1].endpoint == "POST /transactions"
    assert client.patch(
        f"/transactions/{created.json()['id']}", json={"notes": "private notes"},
    ).status_code == 200
    updated = next(
        record for record in collected.records
        if record.user_action == "transaction.update"
    )
    assert "symbol=VWCE (Vanguard)" in updated.getMessage()
    assert updated.levelname == "INFO"
    assert "private notes" not in updated.getMessage()


@pytest.mark.parametrize("name", [None, "", " \r\n\t", "VWCE", "vwce"])
def test_instrument_log_label_without_useful_name(name: str | None) -> None:
    assert instrument_label("VWCE", name) == "VWCE"


def test_instrument_log_labels_are_single_line_and_context_is_scoped() -> None:
    name = "Vanguard\nETF\r\t\x1b[31m\u202e\u2028Fund"
    with instrument_log_context("VWCE", name):
        assert instrument_label("VWCE") == "VWCE (Vanguard ETF [31m Fund)"
        assert instrument_label("OTHER") == "OTHER"
        with instrument_log_context("VWCE", "Other fund"):
            assert instrument_label("VWCE") == "VWCE (Other fund)"
        assert "Vanguard" in instrument_label("VWCE")
    assert instrument_label("VWCE") == "VWCE"
    with pytest.raises(RuntimeError), instrument_log_context("VWCE", "Not leaked"):
        raise RuntimeError("provider failure")
    assert instrument_label("VWCE") == "VWCE"


@pytest.mark.parametrize("fail_lookup", [False, True])
def test_catalog_label_is_optional_and_preserves_pending_work(db, fail_lookup):
    db.add(Instrument(symbol="VWCE", name="Vanguard", asset_type="ETF"))
    db.commit()
    flushed = Portfolio(symbol="AAPL", quantity=1, avg_purchase_price=100)
    pending = Portfolio(symbol="VWCE", quantity=2, avg_purchase_price=100)
    db.add(flushed)
    db.flush()
    db.add(pending)
    connection = db.connection()

    def lookup_error(conn, cursor, statement, parameters, context, executemany):
        if fail_lookup and "instruments.name" in statement:
            return "SELECT name FROM missing_instrument_catalog", ()
        return statement, parameters

    event.listen(connection, "before_cursor_execute", lookup_error, retval=True)
    try:
        assert catalog_label(db, "vwce") == (
            "vwce" if fail_lookup else "vwce (Vanguard)"
        )
        assert pending in db.new
        assert db.get(Portfolio, flushed.id) is flushed
    finally:
        event.remove(connection, "before_cursor_execute", lookup_error)
    db.commit()
    assert set(db.scalars(select(Portfolio.symbol))) == {"AAPL", "VWCE"}


def test_catalog_label_uses_known_name_without_lookup(db, monkeypatch):
    def unexpected_connection():
        pytest.fail("Known names must not require a catalog lookup")

    monkeypatch.setattr(db, "connection", unexpected_connection)
    assert catalog_label(db, "VWCE", "Vanguard\nETF") == "VWCE (Vanguard ETF)"


@pytest.mark.parametrize("name", [None, "", " \n\t", "vwce"])
def test_catalog_label_falls_back_without_useful_catalog_name(db, name):
    if name is not None:
        db.add(Instrument(symbol="VWCE", name=name, asset_type="ETF"))
        db.commit()
    assert catalog_label(db, "VWCE") == "VWCE"


def test_portfolio_logs_keep_contract_when_catalog_lookup_fails(client, db, collected):
    engine = db.get_bind()

    def lookup_error(conn, cursor, statement, parameters, context, executemany):
        if "instruments.name" in statement:
            return "SELECT name FROM missing_instrument_catalog", ()
        return statement, parameters

    event.listen(engine, "before_cursor_execute", lookup_error, retval=True)
    try:
        created = client.post("/portfolio", json={
            "symbol": "VWCE", "quantity": "1", "avg_purchase_price": "100",
        })
        assert created.status_code == 201
        assert client.put("/portfolio/VWCE", json={
            "quantity": "2", "avg_purchase_price": "100",
        }).status_code == 200
        assert client.delete("/portfolio/VWCE").status_code == 204
    finally:
        event.remove(engine, "before_cursor_execute", lookup_error)
    actions = [record for record in collected.records if record.user_action]
    assert [
        (record.levelname, record.user_action, record.endpoint, record.getMessage())
        for record in actions
    ] == [
        ("INFO", f"portfolio.{action}", f"{method} {path}",
         f"Portfolio holding {verb}: id={created.json()['id']} symbol=VWCE")
        for action, method, path, verb in (
            ("create", "POST", "/portfolio", "created"),
            ("update", "PUT", "/portfolio/VWCE", "updated"),
            ("delete", "DELETE", "/portfolio/VWCE", "deleted"),
        )
    ]


@pytest.mark.parametrize("route_symbol", ["VWCE", "vwce"])
def test_portfolio_and_watchlist_logs_use_local_catalog(
    client: TestClient, db: Session, collected: CollectingHandler, route_symbol: str
) -> None:
    db.add(Instrument(symbol="VWCE", name="Vanguard\nETF", asset_type="ETF"))
    db.commit()
    holding = {"symbol": "VWCE", "quantity": "1", "avg_purchase_price": "100"}
    assert client.post("/portfolio", json=holding).status_code == 201
    assert client.post("/portfolio", json=holding).status_code == 409
    assert client.put(f"/portfolio/{route_symbol}", json={
        "quantity": "2", "avg_purchase_price": "100",
    }).status_code == 200
    assert client.post("/watchlist", json={"symbol": "VWCE"}).status_code == 201
    assert client.get(f"/watchlist/{route_symbol}").status_code == 200
    assert client.patch(f"/watchlist/{route_symbol}", json={"reason": "private notes"}).status_code == 200
    assert client.delete(f"/watchlist/{route_symbol}").status_code == 204
    assert client.delete(f"/portfolio/{route_symbol}").status_code == 204
    assert any(
        record.getMessage() == "Fetching watched instrument: symbol=VWCE (Vanguard ETF)"
        for record in collected.records
    )
    records = [
        record for record in collected.records
        if record.user_action and record.user_action.startswith(("portfolio.", "watchlist."))
    ]
    assert len(records) == 7
    assert all("symbol=VWCE (Vanguard ETF)" in record.getMessage() for record in records)
    assert all("\n" not in record.getMessage() for record in records)
    assert all(record.endpoint for record in records)
    assert any(record.levelname == "WARNING" for record in records)
    assert all("private notes" not in record.getMessage() for record in records)


def test_portfolio_delete_error_logs_canonical_symbol(
    client: TestClient, db: Session, collected: CollectingHandler,
) -> None:
    db.add(Instrument(symbol="AAPL", name="Apple", asset_type="STOCK"))
    db.commit()
    holding = client.post("/portfolio", json={
        "symbol": "AAPL", "quantity": "1", "avg_purchase_price": "100",
    })
    assert holding.status_code == 201
    assert client.post("/transactions", json={
        "symbol": "AAPL", "transaction_type": "BUY", "quantity": "1", "price": "100",
    }).status_code == 201
    assert client.delete("/portfolio/aapl").status_code == 409
    rejected = next(
        record for record in collected.records
        if record.user_action == "portfolio.delete"
    )
    assert rejected.getMessage() == (
        "Portfolio holding not deleted, transaction history exists: "
        f"id={holding.json()['id']} symbol=AAPL (Apple)"
    )
    assert rejected.levelname == "WARNING"
    assert rejected.endpoint == "DELETE /portfolio/aapl"


def test_instrument_crud_and_error_logs_use_current_name(
    client: TestClient, collected: CollectingHandler
) -> None:
    payload = {"symbol": "VWCE", "name": "Vanguard", "asset_type": "ETF"}
    assert client.post("/instruments", json=payload).status_code == 201
    assert client.post("/instruments", json=payload).status_code == 409
    assert client.patch("/instruments/VWCE", json={"name": "Renamed fund"}).status_code == 200
    assert client.delete("/instruments/VWCE").status_code == 204
    records = [
        record for record in collected.records
        if record.user_action and record.user_action.startswith("instrument.")
    ]
    assert [record.levelname for record in records] == ["INFO", "WARNING", "INFO", "INFO"]
    assert all("symbol=VWCE (Vanguard)" in record.getMessage() for record in records[:2])
    assert all("symbol=VWCE (Renamed fund)" in record.getMessage() for record in records[2:])


def test_watchlist_logs_use_own_name_without_catalog(
    client: TestClient, collected: CollectingHandler
) -> None:
    assert client.post("/watchlist", json={
        "symbol": "VWCE", "name": "Watchlist fund",
    }).status_code == 201
    assert client.patch("/watchlist/VWCE", json={"name": "Renamed fund"}).status_code == 200
    assert client.delete("/watchlist/VWCE").status_code == 204
    messages = [
        record.getMessage() for record in collected.records
        if record.user_action and record.user_action.startswith("watchlist.")
    ]
    assert "symbol=VWCE (Watchlist fund)" in messages[0]
    assert all("symbol=VWCE (Renamed fund)" in message for message in messages[1:])


def test_routes_do_not_log_request_bodies(
    client: TestClient, collected: CollectingHandler
) -> None:
    response = client.post(
        "/portfolio",
        json={
            "symbol": "VWCE",
            "quantity": "10",
            "avg_purchase_price": "100.00",
            "notes": f"my broker password is {SECRET}",
        },
    )
    assert response.status_code == 201

    assert collected.records
    for record in collected.records:
        assert SECRET not in record.getMessage()


def test_unhandled_errors_are_logged_with_traceback(
    collected: CollectingHandler,
) -> None:
    def failing_db() -> Generator[Session, None, None]:
        raise RuntimeError(f"database unavailable {PASSWORD_KEY}={SECRET}")
        yield  # pragma: no cover

    app.dependency_overrides[get_db] = failing_db
    try:
        with TestClient(app, raise_server_exceptions=False) as test_client:
            response = test_client.get("/portfolio")
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 500
    errors = [record for record in collected.records if record.levelno == logging.ERROR]
    assert len(errors) == 1
    assert errors[0].getMessage() == "Unhandled error while processing GET /portfolio"
    assert errors[0].endpoint == "GET /portfolio"
    assert errors[0].user_action == "request.error"
    assert errors[0].exc_info is not None
    formatted = logging.getLogger(APP_LOGGER_NAME).handlers[0].format(errors[0])
    assert f"RuntimeError: database unavailable {PASSWORD_KEY}=***" in formatted
    assert SECRET not in formatted


def test_server_error_responses_are_logged(collected: CollectingHandler) -> None:
    async def unavailable(scope: dict, receive: object, send: object) -> None:
        await send({"type": "http.response.start", "status": 503, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    test_client = TestClient(RequestContextMiddleware(unavailable))
    assert test_client.get("/anything?token=abc").status_code == 503

    errors = [record for record in collected.records if record.levelno == logging.ERROR]
    assert [record.getMessage() for record in errors] == [
        "Server error response while processing GET /anything: status=503"
    ]
    assert errors[0].endpoint == "GET /anything"


# ============================================================================
# Log endpoints
# ============================================================================

LOGS_API_KEY = "test-logs-key"


@pytest.fixture
def logs_client(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> TestClient:
    monkeypatch.setenv("LOGS_API_KEY", LOGS_API_KEY)
    client.headers["X-API-Key"] = LOGS_API_KEY
    return client


@pytest.mark.parametrize("path", ["/logs", "/logs/summary", "/logs/errors"])
def test_log_endpoints_require_api_key(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    collected: CollectingHandler,
    path: str,
) -> None:
    monkeypatch.setenv("LOGS_API_KEY", LOGS_API_KEY)

    missing = client.get(path)
    wrong = client.get(path, headers={"X-API-Key": "wrong-key"})
    correct = client.get(path, headers={"X-API-Key": LOGS_API_KEY})

    assert missing.status_code == 401
    assert missing.json()["detail"] == "Invalid or missing API key"
    assert wrong.status_code == 401
    assert correct.status_code == 200
    rejections = [
        record.getMessage()
        for record in collected.records
        if record.user_action == "logs.auth"
    ]
    assert rejections == [
        "Rejected log endpoint request: missing API key",
        "Rejected log endpoint request: invalid API key",
    ]
    assert all("wrong-key" not in message for message in rejections)


@pytest.mark.parametrize("configured", [None, "", "   "])
def test_log_endpoints_disabled_without_configured_key(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    configured: str | None,
) -> None:
    if configured is None:
        monkeypatch.delenv("LOGS_API_KEY", raising=False)
    else:
        monkeypatch.setenv("LOGS_API_KEY", configured)

    for headers in ({}, {"X-API-Key": ""}, {"X-API-Key": "anything"}):
        response = client.get("/logs", headers=headers)
        assert response.status_code == 503
        assert "LOGS_API_KEY" in response.json()["detail"]


def test_other_endpoints_do_not_require_api_key(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LOGS_API_KEY", LOGS_API_KEY)

    assert client.get("/health").status_code == 200
    assert client.get("/portfolio").status_code == 200


def test_openapi_declares_api_key_security(client: TestClient) -> None:
    schema = client.get("/openapi.json").json()

    assert schema["components"]["securitySchemes"]["APIKeyHeader"] == {
        "type": "apiKey",
        "in": "header",
        "name": "X-API-Key",
        "description": "Value of LOGS_API_KEY",
    }
    assert schema["paths"]["/logs"]["get"]["security"] == [{"APIKeyHeader": []}]
    assert "security" not in schema["paths"]["/portfolio"]["get"]


@pytest.fixture
def stored_logs(db: Session) -> None:
    now = utcnow()
    db.add_all(
        [
            Log(level="INFO", logger_name="eclipsis.a", message="info recent", timestamp=now - timedelta(hours=1)),
            Log(level="WARNING", logger_name="eclipsis.a", message="warning recent", timestamp=now - timedelta(hours=2)),
            Log(
                level="ERROR",
                logger_name="eclipsis.b",
                message="error recent",
                exception="Traceback (most recent call last):\nRuntimeError: boom",
                user_action="portfolio.create",
                endpoint="POST /portfolio",
                timestamp=now - timedelta(minutes=5),
            ),
            Log(level="ERROR", logger_name="eclipsis.b", message="error 3 days ago", timestamp=now - timedelta(days=3)),
            Log(level="CRITICAL", logger_name="eclipsis.b", message="critical 30 days ago", timestamp=now - timedelta(days=30)),
        ]
    )
    db.commit()


def test_list_logs_filters_by_level_and_days(
    logs_client: TestClient, stored_logs: None
) -> None:
    default = logs_client.get("/logs")
    assert default.status_code == 200
    assert default.json()["total"] == 4
    assert [item["message"] for item in default.json()["items"]] == [
        "error recent",
        "info recent",
        "warning recent",
        "error 3 days ago",
    ]

    errors = logs_client.get("/logs", params={"level": "ERROR", "days": 7})
    assert [item["message"] for item in errors.json()["items"]] == [
        "error recent",
        "error 3 days ago",
    ]
    assert errors.json()["items"][0]["exception"].endswith("RuntimeError: boom")
    assert errors.json()["items"][0]["user_action"] == "portfolio.create"
    assert errors.json()["items"][0]["endpoint"] == "POST /portfolio"

    one_day = logs_client.get("/logs", params={"level": "ERROR", "days": 1})
    assert [item["message"] for item in one_day.json()["items"]] == ["error recent"]

    all_time = logs_client.get("/logs", params={"days": 365, "limit": 2})
    assert all_time.json()["total"] == 5
    assert len(all_time.json()["items"]) == 2


@pytest.mark.parametrize(
    "params",
    [{"level": "TRACE"}, {"days": 0}, {"days": 366}, {"limit": 0}, {"limit": 1001}],
)
def test_list_logs_rejects_invalid_filters(
    logs_client: TestClient, params: dict[str, object]
) -> None:
    assert logs_client.get("/logs", params=params).status_code == 422


def test_logs_summary_counts_last_24_hours(
    logs_client: TestClient, stored_logs: None
) -> None:
    response = logs_client.get("/logs/summary")

    assert response.status_code == 200
    body = response.json()
    assert body["counts"] == {
        "DEBUG": 0,
        "INFO": 1,
        "WARNING": 1,
        "ERROR": 1,
        "CRITICAL": 0,
    }
    assert body["total"] == 3


def test_logs_errors_returns_recent_errors_with_traceback(
    logs_client: TestClient, stored_logs: None
) -> None:
    response = logs_client.get("/logs/errors")
    assert response.status_code == 200
    assert [item["message"] for item in response.json()["items"]] == [
        "error recent",
        "error 3 days ago",
    ]
    assert "Traceback" in response.json()["items"][0]["exception"]

    month = logs_client.get("/logs/errors", params={"days": 31})
    assert [item["level"] for item in month.json()["items"]] == [
        "ERROR",
        "ERROR",
        "CRITICAL",
    ]


def test_logs_written_by_handler_are_returned_by_endpoint(
    logs_client: TestClient, db_handler: DatabaseLogHandler
) -> None:
    logger = logging.getLogger("eclipsis.tests.endpoint")
    logger.addHandler(db_handler)
    try:
        try:
            1 / 0
        except ZeroDivisionError:
            logger.exception("Calculation failed")
    finally:
        logger.removeHandler(db_handler)
    db_handler.flush()

    response = logs_client.get("/logs/errors")

    assert response.json()["total"] == 1
    item = response.json()["items"][0]
    assert item["message"] == "Calculation failed"
    assert item["logger_name"] == "eclipsis.tests.endpoint"
    assert "ZeroDivisionError: division by zero" in item["exception"]
