import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
import httpx

from briefing.manual_research import MODEL, ManualInstrumentResearch, research_window
from briefing.manual_run import deliver_manual_digest, inspect_targets, run_manual_briefing
from briefing.storage_schemas import IncludedInstrument, InstrumentGenerationInput
from services.llm.base import ServiceError
from services.llm.gemini_api_service import GeminiAPIWebSearchEngine
from models import Briefing, Instrument, Portfolio, WatchedInstrument
from sqlalchemy import select


AS_OF = datetime(2026, 10, 17, 15, tzinfo=timezone.utc)


def content(**overrides):
    return {"schema_version": 1, "summary_bullets": ["Test summary"], "items": [{
        "item_key": "issuer:results", "instrument_id": 1, "item_type": "yesterday",
        "headline": "Test headline", "fact_summary": "Test fact, not verified",
        "importance": "high", "novelty": "new", "event_at": None,
        "source_refs": ["https://example.com/report"], **overrides,
    }]}


class Engine:
    models = [MODEL]
    google_search = True
    search_router = None
    last_response_metadata = {"grounding": {"queries": 1, "chunks": 1}}

    def __init__(self, payload):
        self.answer = json.dumps(payload)
        self.questions = []

    def ask(self, question):
        self.questions.append(question)
        return self.answer


def generate(engine):
    research = ManualInstrumentResearch(engine, {
        1: SimpleNamespace(id=1, symbol="AAA", name="Test issuer", asset_type="STOCK", currency="PLN"),
    })
    return research.generate(InstrumentGenerationInput(
        instrument_id=1, as_of=AS_OF,
        inclusions=(IncludedInstrument(instrument_id=1, included_reason="portfolio"),),
    ))


def test_manual_research_is_one_call_partial_and_retains_sources():
    engine = Engine(content())
    result = generate(engine)
    assert len(engine.questions) == 1
    assert result.status == "partial"
    assert result.model_name == MODEL
    assert "https://example.com/report" in result.rendered_markdown
    assert "quantity" not in engine.questions[0]
    assert "avg_purchase_price" not in engine.questions[0]


@pytest.mark.parametrize("changes", [
    {"instrument_id": 2}, {"source_refs": []},
    {"source_refs": ["javascript:alert(1)"]},
    {"source_refs": ["https://user:secret@example.com"]},
])
def test_manual_research_rejects_invalid_result_without_retry(changes):
    engine = Engine(content(**changes))
    with pytest.raises(ServiceError, match="no retry"):
        generate(engine)
    assert len(engine.questions) == 1


def test_manual_research_does_not_repair_or_regenerate_invalid_json():
    engine = Engine({})
    engine.answer = "not JSON"
    with pytest.raises(ServiceError):
        generate(engine)
    assert len(engine.questions) == 1


def test_manual_research_captures_raw_answer_before_validation():
    engine = Engine({})
    captured = []
    research = ManualInstrumentResearch(engine, {
        1: SimpleNamespace(id=1, symbol="AAA", name="Test", asset_type="STOCK", currency="PLN"),
    }, answer_sink=lambda instrument_id, answer: captured.append((instrument_id, answer)))
    with pytest.raises(ServiceError):
        research.generate(InstrumentGenerationInput(
            instrument_id=1, as_of=AS_OF,
            inclusions=(IncludedInstrument(instrument_id=1, included_reason="portfolio"),),
        ))
    assert captured == [(1, "{}")]
    assert len(engine.questions) == 1


@pytest.mark.parametrize("metadata", [
    None, {}, {"grounding": {}}, {"grounding": {"queries": 0, "chunks": 1}},
    {"grounding": {"queries": 1, "chunks": 0}},
    {"grounding": {"queries": True, "chunks": 1}},
])
def test_manual_research_rejects_ungrounded_json_without_retry(metadata):
    engine = Engine(content())
    engine.last_response_metadata = metadata
    with pytest.raises(ServiceError, match="no confirmed Search"):
        generate(engine)
    assert len(engine.questions) == 1


def test_api_exposes_grounding_without_query_text_and_clears_it_after_error(monkeypatch):
    monkeypatch.setenv("GEMINI_API_GOOGLE_SEARCH", "true")
    replies = [httpx.Response(200, json={
        "candidates": [{"content": {"parts": [{"text": "Answer"}]},
                        "groundingMetadata": {"webSearchQueries": ["private query"],
                                              "groundingChunks": [{"web": {"uri": "https://example.com"}}]}}],
        "usageMetadata": {"promptTokenCount": 10},
    }), httpx.Response(500, json={"error": {"message": "fixture"}})]
    with httpx.Client(transport=httpx.MockTransport(lambda request: replies.pop(0))) as client:
        engine = GeminiAPIWebSearchEngine(api_key="fixture", models=["fixture"], client=client)
        assert engine.last_response_metadata is None
        assert engine.ask("Question") == "Answer"
        assert engine.last_response_metadata["grounding"] == {"queries": 1, "chunks": 1}
        assert engine.last_response_metadata["usage"] == {"input": 10}
        assert "private query" not in str(engine.last_response_metadata)
        with pytest.raises(ServiceError):
            engine.ask("Question")
        assert engine.last_response_metadata is None


def test_manual_research_forbids_fallback_and_disabled_search():
    engine = Engine(content())
    engine.models = [MODEL, "gemini-3.8-flash"]
    with pytest.raises(ValueError):
        generate(engine)
    assert not engine.questions


@pytest.mark.parametrize("date,expected_hours", [
    (datetime(2026, 3, 29, 12, tzinfo=timezone.utc), 47),
    (datetime(2026, 10, 25, 12, tzinfo=timezone.utc), 49),
])
def test_manual_calendar_windows_respect_warsaw_dst(date, expected_hours):
    start, end = research_window(date)
    assert (end.astimezone(timezone.utc) - start.astimezone(timezone.utc)).total_seconds() == expected_hours * 3600


def seed_targets(db, same_symbol=False):
    db.add(Portfolio(symbol="AAA", quantity=136, avg_purchase_price="38.99", currency="PLN"))
    db.add(WatchedInstrument(symbol="AAA" if same_symbol else "BBB"))
    db.commit()


class ResearchEngine(Engine):
    def ask(self, question):
        self.questions.append(question)
        context = json.loads(question.rsplit("\n", 1)[1])["context"]
        return json.dumps(content(instrument_id=context["instrument_id"]))


def test_manual_preview_is_read_only_and_reports_missing_catalog(db):
    seed_targets(db)
    assert inspect_targets(db) == [
        {"symbol": "AAA", "reasons": ["portfolio"], "instrument_id": None},
        {"symbol": "BBB", "reasons": ["watchlist"], "instrument_id": None},
    ]
    assert not db.scalars(select(Instrument)).all()


def test_manual_run_records_two_notes_and_digest_without_portfolio_mutation(db, session_factory):
    seed_targets(db)
    fake = ResearchEngine(content())
    result = run_manual_briefing(session_factory, lambda: fake, as_of=AS_OF,
                                 registrations={"AAA": ("STOCK", "PLN"), "BBB": ("ETF", "EUR")})
    assert len(fake.questions) == 2
    assert len(result["note_ids"]) == 2
    assert result["status"] == "partial"
    assert "https://example.com/report" in result["preview"]
    db.expire_all()
    assert db.scalar(select(Portfolio.quantity)) == 136
    assert str(db.scalar(select(Portfolio.avg_purchase_price))) == "38.99"
    assert db.scalar(select(WatchedInstrument.symbol)) == "BBB"
    digest = db.get(Briefing, result["daily_digest_id"])
    assert set(digest.payload["source_briefing_ids"]) == set(result["note_ids"])
    assert len(db.scalars(select(Briefing)).all()) == 3
    with pytest.raises(ValueError, match="already exist"):
        run_manual_briefing(session_factory, lambda: fake, as_of=AS_OF)
    assert len(fake.questions) == 2


def test_manual_run_deduplicates_portfolio_and_watchlist(db, session_factory):
    seed_targets(db, same_symbol=True)
    fake = ResearchEngine(content())
    result = run_manual_briefing(session_factory, lambda: fake, as_of=AS_OF,
                                 registrations={"AAA": ("STOCK", "PLN")})
    assert len(fake.questions) == 1
    assert len(result["note_ids"]) == 1
    assert result["targets"][0]["reasons"] == ["portfolio", "watchlist"]


def test_manual_run_missing_catalog_blocks_before_engine_creation(db, session_factory):
    seed_targets(db)

    def unexpected():
        pytest.fail("Engine must not be constructed")

    with pytest.raises(ValueError, match="Missing catalog"):
        run_manual_briefing(session_factory, unexpected, as_of=AS_OF)


def test_manual_run_empty_watchlist_blocks_before_generation(db, session_factory):
    db.add(Portfolio(symbol="AAA", quantity=1, avg_purchase_price=1))
    db.commit()
    with pytest.raises(ValueError, match="exactly one"):
        run_manual_briefing(session_factory, lambda: None, as_of=AS_OF)


@pytest.mark.parametrize("fail", [False, True])
def test_manual_delivery_is_stored_before_send_and_never_retried(db, session_factory, fail):
    seed_targets(db)
    result = run_manual_briefing(session_factory, lambda: ResearchEngine(content()), as_of=AS_OF,
                                 registrations={"AAA": ("STOCK", "PLN"), "BBB": ("ETF", "EUR")})
    calls = []

    def send(message):
        with session_factory() as session:
            assert session.get(Briefing, result["daily_digest_id"]).delivery_status == "sending"
        calls.append(message)
        if fail:
            raise TimeoutError("Unknown delivery outcome")

    if fail:
        with pytest.raises(TimeoutError):
            deliver_manual_digest(session_factory, result["daily_digest_id"], send)
    else:
        assert deliver_manual_digest(session_factory, result["daily_digest_id"], send) >= 1
    db.expire_all()
    assert db.get(Briefing, result["daily_digest_id"]).delivery_status == ("unknown" if fail else "sent")
    previous_calls = len(calls)
    with pytest.raises(ValueError, match="already attempted"):
        deliver_manual_digest(session_factory, result["daily_digest_id"], send)
    assert len(calls) == previous_calls