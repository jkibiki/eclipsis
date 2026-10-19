from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Barrier
import json

import httpx
import pytest
from sqlalchemy import create_engine, inspect, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker

from models import ApiUsage, GeminiUsageEvent, upgrade_gemini_usage_events
from services.error_handling import classify
from services.llm.base import ServiceError
from services.llm.gemini_api_service import GeminiAPIWebSearchEngine
from services.llm.factory import WEB_SEARCH_ENGINES, web_search_factory
from services.llm.usage_ledger import (
    GeminiUsageLedger, response_metadata, search_purpose,
)


NOW = datetime(2026, 10, 17, 12, tzinfo=timezone.utc)


def ledger(session_factory, **kwargs):
    return GeminiUsageLedger(session_factory, clock=lambda: NOW, **kwargs)


def complete(store, event_id, **kwargs):
    values = dict(sent=True, status="success", http_status=200, error_kind=None,
                  latency_ms=12, usage={"input": 83, "output": 377, "total": 460},
                  grounding={"queries": 3}, model_version="gemini-3.1-flash-lite")
    values.update(kwargs)
    store.complete(event_id, **values)


def test_metadata_preserves_missing_thinking_and_rejects_invalid_values():
    assert response_metadata({"usageMetadata": {
        "promptTokenCount": 83, "candidatesTokenCount": 377, "totalTokenCount": 460,
        "thoughtsTokenCount": True, "cachedContentTokenCount": -1,
    }}) == ({"input": 83, "output": 377, "total": 460}, {})
    for payload in (None, [], {"candidates": [None]}, {"usageMetadata": "bad"}):
        assert response_metadata(payload) == ({}, {})


def test_reservation_settles_to_exact_queries(session_factory):
    store = ledger(session_factory)
    event_id = store.reserve("gemini-3.1-flash-lite", True)
    assert store.snapshot()["used"] == 3
    assert store.snapshot()["estimated_units"] == 3
    complete(store, event_id)
    assert store.snapshot()["used"] == 3
    assert store.snapshot()["observed_queries"] == 3
    assert store.snapshot()["estimated_units"] == 0
    assert ledger(session_factory).snapshot()["used"] == 3
    with session_factory() as session:
        event = session.get(GeminiUsageEvent, event_id)
        assert (event.input_tokens, event.output_tokens, event.thinking_tokens) == (83, 377, None)
        assert event.total_tokens == 460
        assert event.model_version == "gemini-3.1-flash-lite"
        assert event.latency_ms == 12
    assert store.daily_report()[0]["thinking_tokens"] is None
    assert store.daily_report()[0]["thinking_tokens_known_events"] == 0


def test_usage_events_are_grouped_by_purpose_and_sent_attempts(session_factory):
    store = ledger(session_factory)
    ask_id = store.reserve("lite", True)
    lookup_id = store.reserve("lite", True, purpose="instrument_lookup")
    with search_purpose("daily_briefing"):
        daily_id = store.reserve("lite", True)
    complete(store, lookup_id, grounding={"queries": 2})
    complete(store, daily_id, grounding={"queries": 1})
    complete(store, ask_id, sent=False, status="error", grounding={})

    with session_factory() as session:
        lookup = session.get(GeminiUsageEvent, lookup_id)
        daily = session.get(GeminiUsageEvent, daily_id)
        ask = session.get(GeminiUsageEvent, ask_id)
        assert (lookup.purpose, lookup.http_sent) == ("instrument_lookup", True)
        assert (daily.purpose, daily.http_sent) == ("daily_briefing", True)
        assert (ask.purpose, ask.http_sent) == ("ask", False)

    rows = {row["purpose"]: row for row in store.usage_by_purpose()}
    assert rows["instrument_lookup"]["http_attempts"] == 1
    assert rows["instrument_lookup"]["observed_queries"] == 2
    assert rows["daily_briefing"]["http_attempts"] == 1
    assert rows["daily_briefing"]["observed_queries"] == 1
    assert rows["ask"]["http_attempts"] == 0
    assert rows["ask"]["estimated_units"] == 0


def test_quota_summary_counts_only_api_responses_and_sent_attempts(session_factory):
    store = ledger(session_factory)
    store.import_search_baseline("quota", 49, NOW)
    complete(store, store.reserve("lite", True))
    complete(store, store.reserve("lite", True), grounding={})
    complete(store, store.reserve("lite", True), grounding={"queries": 0})
    complete(store, store.reserve("lite", False), grounding={})
    complete(store, store.reserve("lite", True), status="error", http_status=500, grounding={})
    complete(store, store.reserve("lite", True), sent=False, status="error", grounding={})
    store.reserve("lite", True)
    assert store.quota_summary() == {
        "responses": 4, "http_attempts": 5, "http_failed": 1,
        "search_unconfirmed": 2, "unknown_http_attempts": 0,
    }
    later = GeminiUsageLedger(session_factory, clock=lambda: NOW + timedelta(days=30))
    assert set(later.quota_summary().values()) == {0}


def test_existing_usage_rows_migrate_to_legacy_purpose(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'legacy-usage.sqlite'}")
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql(
                "CREATE TABLE gemini_usage_events (id VARCHAR(64) PRIMARY KEY, "
                "started_at DATETIME, status VARCHAR(20), http_status INTEGER, "
                "search_units INTEGER NOT NULL DEFAULT 0)"
            )
            connection.exec_driver_sql(
                "INSERT INTO gemini_usage_events (id, started_at, status, http_status) "
                "VALUES ('legacy-event', '2026-10-18 00:00:00', 'error', NULL), "
                "('legacy-success', '2026-10-18 00:01:00', 'success', 200)"
            )
        upgrade_gemini_usage_events(engine)
        upgrade_gemini_usage_events(engine)
        columns = {column["name"] for column in inspect(engine).get_columns("gemini_usage_events")}
        assert {"purpose", "http_sent"}.issubset(columns)
        with engine.connect() as connection:
            assert connection.exec_driver_sql(
                "SELECT purpose, http_sent FROM gemini_usage_events WHERE id='legacy-event'"
            ).one() == ("legacy", None)
            assert connection.exec_driver_sql(
                "SELECT purpose, http_sent FROM gemini_usage_events WHERE id='legacy-success'"
            ).one() == ("legacy", 1)
    finally:
        engine.dispose()


def test_budget_blocks_before_next_send_and_expires_after_thirty_days(session_factory):
    store = ledger(session_factory, limit=4, reservation=4)
    event_id = store.reserve("lite", True)
    with pytest.raises(ServiceError) as error:
        store.reserve("flash", True)
    assert error.value.kind == "search_budget"
    complete(store, event_id)
    later = GeminiUsageLedger(session_factory, clock=lambda: NOW + timedelta(days=30),
                              limit=4, reservation=4)
    assert later.snapshot()["used"] == 0
    later.reserve("flash", True)


@pytest.mark.parametrize("status,grounding", [
    ("error", {}), ("error", {"queries": 2}), ("success", {}),
])
def test_unknown_or_failed_search_keeps_reservation(session_factory, status, grounding):
    store = ledger(session_factory)
    event_id = store.reserve("lite", True)
    complete(store, event_id, status=status, grounding=grounding)
    snapshot = store.snapshot()
    assert snapshot["used"] == 3
    assert snapshot["observed_queries"] == grounding.get("queries", 0)
    assert snapshot["estimated_units"] == 3 - grounding.get("queries", 0)


def test_unsent_attempt_releases_reservation(session_factory):
    store = ledger(session_factory)
    event_id = store.reserve("lite", True)
    complete(store, event_id, sent=False, status="error", grounding={})
    assert store.snapshot()["used"] == 0


def test_no_search_still_records_tokens_without_budget_charge(session_factory):
    store = ledger(session_factory)
    event_id = store.reserve("lite", False)
    complete(store, event_id, grounding={})
    assert store.snapshot()["used"] == 0
    assert store.daily_report()[0]["input_tokens"] == 83


def test_baseline_is_archival_and_does_not_consume_search_budget(session_factory):
    store = ledger(session_factory)
    assert store.import_search_baseline("20261015-16", 49, NOW)
    assert not store.import_search_baseline("20261015-16", 49, NOW)
    assert store.snapshot()["used"] == 0
    assert store.snapshot()["remaining"] == 4000
    assert store.snapshot()["observed_queries"] == 0
    assert store.snapshot()["estimated_units"] == 0
    assert store.daily_report() == []
    small_budget = ledger(session_factory, limit=3)
    small_budget.reserve("lite", True)
    assert small_budget.snapshot()["used"] == 3
    with session_factory() as session:
        assert session.get(GeminiUsageEvent, "baseline-20261015-16").search_queries == 49
    with pytest.raises(ValueError, match="different values"):
        store.import_search_baseline("20261015-16", 50, NOW)


def test_legacy_units_are_recalculated_without_rewriting_evidence(session_factory):
    store = ledger(session_factory)
    store.import_search_baseline("history", 49, NOW)
    measured_id = store.reserve("lite", True)
    complete(store, measured_id, grounding={"queries": 3})
    for number in range(7):
        complete(store, store.reserve(f"unknown-{number}", True), grounding={})
    complete(store, store.reserve("lite", True), grounding={"queries": 2})
    complete(store, store.reserve("lite", True), grounding={"queries": 2})
    with session_factory() as session, session.begin():
        session.get(GeminiUsageEvent, "baseline-history").search_units = 59
        for event in session.scalars(select(GeminiUsageEvent).where(
            GeminiUsageEvent.source == "api",
        )):
            event.search_units = (
                32 if event.search_queries is None else (event.search_queries * 120 + 99) // 100
            )
    snapshot = store.snapshot()
    assert snapshot["used"] == 28
    assert "billed_units" not in snapshot
    assert snapshot["observed_queries"] == 7
    assert snapshot["estimated_units"] == 21
    assert sum(row["search_units"] for row in store.daily_report()) == 28
    with session_factory() as session:
        assert session.get(GeminiUsageEvent, "baseline-history").search_units == 59
        assert session.get(GeminiUsageEvent, measured_id).search_units == 4


@pytest.mark.parametrize("factor", [1, 3, 5])
def test_budget_uses_metadata_plus_unknown_calls_times_current_factor(session_factory, factor):
    store = ledger(session_factory)
    store.import_search_baseline("comparison-only", 49, NOW)
    complete(store, store.reserve("lite", True), grounding={"queries": 12})
    for number in range(15):
        complete(store, store.reserve(f"unknown-{number}", True), grounding={})
    snapshot = ledger(session_factory, reservation=factor).snapshot()
    assert snapshot["used"] == 12 + 15 * factor
    assert snapshot["estimated_units"] == 15 * factor
    assert snapshot["observed_queries"] == 12
    assert snapshot["remaining"] == 4000 - (12 + 15 * factor)


def test_known_zero_queries_are_not_estimated(session_factory):
    store = ledger(session_factory)
    complete(store, store.reserve("lite", True), grounding={"queries": 0})
    assert store.snapshot()["used"] == 0
    assert store.snapshot()["estimated_units"] == 0


def test_released_attempt_does_not_charge_reported_queries(session_factory):
    store = ledger(session_factory)
    complete(store, store.reserve("lite", True), sent=False, status="error")
    assert store.snapshot()["used"] == 0
    assert store.snapshot()["observed_queries"] == 0


def test_legacy_units_do_not_block_new_reservations(session_factory):
    store = ledger(session_factory, limit=6)
    event_id = store.reserve("lite", True)
    complete(store, event_id, grounding={})
    with session_factory() as session, session.begin():
        session.get(GeminiUsageEvent, event_id).search_units = 32
    store.reserve("lite", True)
    assert store.snapshot()["used"] == 6


def test_storage_failure_is_fail_closed():
    def unavailable():
        raise OperationalError("fixture", {}, Exception("offline"))
    store = GeminiUsageLedger(session_factory=unavailable)
    with pytest.raises(ServiceError) as error:
        store.reserve("lite", True)
    assert error.value.kind == "usage_storage"


def test_large_response_can_exceed_reservation_but_blocks_future_calls(session_factory):
    store = ledger(session_factory, limit=4, reservation=4)
    event_id = store.reserve("lite", True)
    complete(store, event_id, grounding={"queries": 10})
    assert store.snapshot()["used"] == 10
    with pytest.raises(ServiceError):
        store.reserve("lite", True)


def test_completed_event_cannot_be_settled_twice(session_factory):
    store = ledger(session_factory)
    event_id = store.reserve("lite", True)
    complete(store, event_id)
    with pytest.raises(ServiceError):
        complete(store, event_id)
    with session_factory() as session:
        assert len(session.scalars(select(GeminiUsageEvent)).all()) == 1


def test_adapter_persists_tokens_and_excludes_thought_text(monkeypatch, session_factory):
    monkeypatch.setenv("GEMINI_API_GOOGLE_SEARCH", "true")
    payload = {
        "modelVersion": "gemini-3.8-flash",
        "usageMetadata": {"promptTokenCount": 83, "candidatesTokenCount": 377,
                          "thoughtsTokenCount": 200, "totalTokenCount": 660},
        "candidates": [{"content": {"parts": [
            {"text": "private thinking", "thought": True}, {"text": "Answer"},
        ]}, "groundingMetadata": {
            "webSearchQueries": ["private query", "query two"],
            "groundingChunks": [{"web": {
                "uri": "https://example.com/pzu", "title": "PZU investor relations",
            }}],
        }}],
    }
    store = ledger(session_factory)
    with httpx.Client(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, json=payload),
    )) as client:
        engine = GeminiAPIWebSearchEngine(api_key="fixture", client=client, usage_ledger=store)
        assert engine.ask("private question") == "Answer"
        assert engine.last_response_metadata["sources"] == [{
            "title": "PZU investor relations", "uri": "https://example.com/pzu",
        }]
    row = store.daily_report()[0]
    assert row["thinking_tokens"] == 200
    assert row["output_tokens"] == 377
    assert row["search_queries"] == 2
    assert row["search_units"] == 2
    assert "private" not in str(row)


def test_adapter_budget_failure_does_not_send_or_fallback(monkeypatch, session_factory):
    monkeypatch.setenv("GEMINI_API_GOOGLE_SEARCH", "true")
    store = ledger(session_factory, limit=4, reservation=4)
    store.reserve("lite", True)
    requests = []
    with httpx.Client(transport=httpx.MockTransport(lambda request: requests.append(request))) as client:
        engine = GeminiAPIWebSearchEngine(api_key="fixture", client=client, usage_ledger=store)
        with pytest.raises(ServiceError) as error:
            engine.ask("Question")
    assert error.value.kind == "search_budget"
    assert requests == []


def test_adapter_timeout_and_fallback_have_separate_reservations(monkeypatch, session_factory):
    monkeypatch.setenv("GEMINI_API_GOOGLE_SEARCH", "true")
    monkeypatch.delenv("GEMINI_API_MODELS", raising=False)
    attempts = []

    def respond(request):
        attempts.append(request)
        if len(attempts) == 1:
            raise httpx.ReadTimeout("fixture", request=request)
        return httpx.Response(200, json={"candidates": [{
            "content": {"parts": [{"text": "Answer"}]},
            "groundingMetadata": {"webSearchQueries": ["query"]},
        }]})

    store = ledger(session_factory)
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        engine = GeminiAPIWebSearchEngine(
            api_key="fixture", client=client, usage_ledger=store,
            models=["gemini-3.1-flash-lite", "gemini-3.8-flash"],
        )
        assert engine.ask("Question") == "Answer"
    assert len(attempts) == 2
    assert store.snapshot()["used"] == 4
    assert store.snapshot()["observed_queries"] == 1
    assert store.snapshot()["estimated_units"] == 3
    with session_factory() as session:
        events = session.scalars(select(GeminiUsageEvent).order_by(GeminiUsageEvent.started_at,
                                                                  GeminiUsageEvent.model)).all()
        assert {event.status for event in events} == {"error", "success"}
        assert {event.model for event in events} == {"gemini-3.1-flash-lite", "gemini-3.8-flash"}


def test_invalid_answer_still_records_usage(monkeypatch, session_factory):
    monkeypatch.setenv("GEMINI_API_GOOGLE_SEARCH", "true")
    store = ledger(session_factory)
    with httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200, json={
        "usageMetadata": {"promptTokenCount": 12, "thoughtsTokenCount": 80},
        "candidates": [],
    }))) as client:
        engine = GeminiAPIWebSearchEngine(api_key="fixture", client=client, usage_ledger=store)
        with pytest.raises(ServiceError):
            engine.ask("Question")
    assert store.daily_report()[0]["thinking_tokens"] == 80
    assert store.snapshot()["used"] == 3


@pytest.mark.parametrize("kind", ["search_budget", "usage_storage"])
def test_provider_fallback_cannot_bypass_usage_protection(monkeypatch, kind):
    calls = []

    class Blocked:
        def ask(self, question):
            raise ServiceError("blocked", kind)

    class OtherProvider:
        def ask(self, question):
            calls.append(question)
            return "bypass"

    monkeypatch.setenv("GEMINI_SEARCH_ROUTER_ENABLED", "false")
    monkeypatch.setenv("WEB_SEARCH_FALLBACK", "fixture-other")
    monkeypatch.setitem(WEB_SEARCH_ENGINES, "gemini", Blocked)
    monkeypatch.setitem(WEB_SEARCH_ENGINES, "fixture-other", OtherProvider)
    with pytest.raises(ServiceError):
        web_search_factory("gemini").ask("Question")
    assert calls == []
    assert classify(ServiceError("blocked", kind)) == kind


def test_configured_search_exposes_google_search_and_grounding_metadata(monkeypatch):
    calls = []

    class GroundedSearch:
        google_search = True
        last_response_metadata = {
            "grounding": {"queries": 1, "chunks": 1},
            "sources": [{"title": "PZU", "uri": "https://example.com/pzu"}],
        }

        def ask(self, question):
            return '{"symbol":"PZU.WA"}'

        def ask_with_instructions(self, question, instructions):
            calls.append((question, instructions))
            return '{"symbol":"PZU.WA"}'

    monkeypatch.setenv("GEMINI_API_GOOGLE_SEARCH", "true")
    monkeypatch.setenv("GEMINI_SEARCH_ROUTER_ENABLED", "false")
    monkeypatch.setitem(WEB_SEARCH_ENGINES, "gemini", GroundedSearch)
    search = web_search_factory("gemini")
    assert search.google_search is True
    assert search.ask_with_instructions("PZU", "JSON only") == '{"symbol":"PZU.WA"}'
    assert calls == [("PZU", "JSON only")]
    assert search.last_response_metadata["grounding"]["queries"] == 1
    assert search.last_response_metadata["sources"][0]["uri"] == "https://example.com/pzu"


def test_gemini_search_instructions_bypass_general_prose_prompt(monkeypatch, session_factory):
    monkeypatch.setenv("GEMINI_API_GOOGLE_SEARCH", "true")
    requests = []
    payload = {"candidates": [{"content": {"parts": [{"text": '{"ok":true}'}]},
                               "groundingMetadata": {
                                   "webSearchQueries": ["PZU ticker"],
                                   "groundingChunks": [{"web": {
                                       "uri": "https://example.com/pzu", "title": "PZU",
                                   }}],
                               }}]}

    def respond(request):
        requests.append(request.read().decode())
        return httpx.Response(200, json=payload)

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        engine = GeminiAPIWebSearchEngine(
            api_key="fixture", client=client, usage_ledger=ledger(session_factory),
        )
        assert engine.ask_with_instructions("PZU", "Return JSON only") == '{"ok":true}'
    request = json.loads(requests[0])
    prompt = request["contents"][0]["parts"][0]["text"]
    assert "Return JSON only" in prompt
    assert "User-provided instrument name" in prompt
    assert "czytelnie dla Telegrama" not in prompt


def test_quota_shows_local_budget_even_when_monitoring_is_unavailable(session_factory):
    from telegram_bot import _quota_status

    class UnavailableReader:
        def read(self):
            raise TimeoutError("fixture")

    store = GeminiUsageLedger(session_factory=session_factory)
    store.import_search_baseline("history", 49, datetime.now(timezone.utc))
    store.reserve("gemini-3.1-flash-lite", True)
    lookup_id = store.reserve("gemini-3.1-flash-lite", True, purpose="instrument_lookup")
    complete(store, lookup_id)
    text = _quota_status(UnavailableReader())
    assert "• Wykorzystano: 6 / 4000" in text
    assert "• Zapytania z metadanych Gemini: 3" in text
    assert "• Szacowane jednostki: 3" in text
    assert "• Pozostało: 3994" in text
    assert "Mapowanie" in text
    assert "Pytania" in text
    assert "Monitoring" not in text
    assert "49" not in text


@pytest.mark.parametrize("unknown", [0, 1])
def test_quota_only_mentions_unknown_http_status_when_nonzero(monkeypatch, unknown):
    from telegram_bot import _quota_status

    class Store:
        @staticmethod
        def snapshot():
            return {
                "observed_queries": 0, "used": 3, "limit": 4000,
                "estimated_units": 3, "remaining": 3997, "reservation": 3,
            }

        @staticmethod
        def usage_by_purpose():
            return [{
                "purpose": "legacy", "http_attempts": 0,
                "unknown_http_attempts": unknown, "observed_queries": 0,
                "estimated_units": 3,
            }]

    monkeypatch.setattr(
        "services.llm.usage_ledger.GeminiUsageLedger.from_env", lambda: Store(),
    )

    class UnavailableReader:
        def read(self):
            raise TimeoutError("fixture")

    text = _quota_status(UnavailableReader())
    assert ("Wywołania z nieznanym statusem wysłania API: 1" in text) == bool(unknown)


def test_concurrent_reservations_cannot_oversubscribe_budget(session_factory, tmp_path):
    temporary_engine = None
    if session_factory.kw["bind"].dialect.name == "sqlite":
        temporary_engine = create_engine(f"sqlite:///{tmp_path / 'usage.sqlite'}",
                                         connect_args={"timeout": 15})
        ApiUsage.__table__.create(temporary_engine)
        GeminiUsageEvent.__table__.create(temporary_engine)
        session_factory = sessionmaker(bind=temporary_engine)
    barrier = Barrier(8)

    def reserve_one(number):
        barrier.wait()
        try:
            ledger(session_factory, limit=4, reservation=4).reserve(f"fixture-{number}", True)
            return "reserved"
        except ServiceError as exc:
            return exc.kind

    try:
        with ThreadPoolExecutor(max_workers=8) as executor:
            results = list(executor.map(reserve_one, range(8)))
        assert results.count("reserved") == 1
        assert results.count("search_budget") == 7
        assert ledger(session_factory, limit=4, reservation=4).snapshot()["used"] == 4
    finally:
        if temporary_engine is not None:
            temporary_engine.dispose()


@pytest.mark.parametrize("limit,reservation", [(0, 32), (4001, 32), (4, 5), (True, 1)])
def test_invalid_budget_settings_cannot_disable_protection(limit, reservation):
    with pytest.raises(ValueError):
        GeminiUsageLedger(limit=limit, reservation=reservation)