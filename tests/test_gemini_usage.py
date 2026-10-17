from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Barrier

import httpx
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker

from models import ApiUsage, GeminiUsageEvent
from services.error_handling import classify
from services.llm.base import ServiceError
from services.llm.gemini_api_service import GeminiAPIWebSearchEngine
from services.llm.factory import WEB_SEARCH_ENGINES, web_search_factory
from services.llm.usage_ledger import GeminiUsageLedger, response_metadata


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


def test_reservation_settles_to_queries_plus_twenty_percent(session_factory):
    store = ledger(session_factory)
    event_id = store.reserve("gemini-3.1-flash-lite", True)
    assert store.snapshot()["used"] == 32
    complete(store, event_id)
    assert store.snapshot()["used"] == 4
    assert ledger(session_factory).snapshot()["used"] == 4
    with session_factory() as session:
        event = session.get(GeminiUsageEvent, event_id)
        assert (event.input_tokens, event.output_tokens, event.thinking_tokens) == (83, 377, None)
        assert event.total_tokens == 460
        assert event.model_version == "gemini-3.1-flash-lite"
        assert event.latency_ms == 12
    assert store.daily_report()[0]["thinking_tokens"] is None
    assert store.daily_report()[0]["thinking_tokens_known_events"] == 0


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
    assert store.snapshot()["used"] == 32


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


def test_baseline_is_idempotent_and_counts_billing_without_fabricated_tokens(session_factory):
    store = ledger(session_factory)
    assert store.import_search_baseline("20261015-16", 49, NOW)
    assert not store.import_search_baseline("20261015-16", 49, NOW)
    assert store.snapshot()["used"] == 59
    assert store.snapshot()["observed_queries"] is None
    assert store.daily_report()[0]["input_tokens"] is None
    with pytest.raises(ValueError, match="different values"):
        store.import_search_baseline("20261015-16", 50, NOW)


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
    assert store.snapshot()["used"] == 12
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
        ]}, "groundingMetadata": {"webSearchQueries": ["private query", "query two"]}}],
    }
    store = ledger(session_factory)
    with httpx.Client(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, json=payload),
    )) as client:
        engine = GeminiAPIWebSearchEngine(api_key="fixture", client=client, usage_ledger=store)
        assert engine.ask("private question") == "Answer"
    row = store.daily_report()[0]
    assert row["thinking_tokens"] == 200
    assert row["output_tokens"] == 377
    assert row["search_queries"] == 2
    assert row["search_units"] == 3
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
        engine = GeminiAPIWebSearchEngine(api_key="fixture", client=client, usage_ledger=store)
        assert engine.ask("Question") == "Answer"
    assert len(attempts) == 2
    assert store.snapshot()["used"] == 34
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
    assert store.snapshot()["used"] == 32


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


def test_quota_shows_local_budget_even_when_monitoring_is_unavailable(session_factory):
    from telegram_bot import _quota_status

    class UnavailableReader:
        def read(self):
            raise TimeoutError("fixture")

    store = GeminiUsageLedger(session_factory=session_factory)
    store.reserve("gemini-3.1-flash-lite", True)
    text = _quota_status(UnavailableReader())
    assert "Zajete jednostki ochronne: 32/4000" in text
    assert "Pozostalo: 3968" in text
    assert "UNKNOWN" in text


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