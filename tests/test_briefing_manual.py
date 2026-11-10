import json
from datetime import datetime, timedelta, timezone
from html import escape
from html.parser import HTMLParser
from types import SimpleNamespace

import pytest
import httpx

from briefing.manual_research import (
    MODEL, ManualInstrumentResearch, research_window, weekly_research_window,
)
from briefing.manual_run import deliver_manual_digest, inspect_targets, run_manual_briefing
from briefing.pipeline import BriefingPipeline
from briefing.repository import BriefingRepository
from briefing.storage_schemas import IncludedInstrument, InstrumentGenerationInput
from services.llm.base import ServiceError
from services.llm.gemini_api_service import GeminiAPIWebSearchEngine
from services.llm.usage_ledger import current_search_purpose
from services.telegram_formatting import escape_markdown, format_ask_messages
from models import Briefing, Instrument, PortfolioLedgerEvent, WatchedInstrument
from sqlalchemy import select


AS_OF = datetime(2026, 10, 17, 15, tzinfo=timezone.utc)


def add_ledger_holding(db, symbol, quantity=1, unit_price=1, currency="PLN"):
    db.add(PortfolioLedgerEvent(
        event_type="BUY", symbol=symbol, broker="MBANK", account_type="STANDARD",
        quantity=quantity, unit_price=unit_price, currency=currency,
        fx_rate_to_base=1 if currency == "PLN" else 4.3,
        occurred_at=AS_OF.replace(tzinfo=None),
    ))


def content():
    return "Test fact, not verified. Source: https://example.com/report"


def assert_no_removed_notices(text):
    assert "Material testowy AI." not in text
    assert "Zrodla i twierdzenia wymagaja niezaleznej weryfikacji." not in text
    assert "UWAGA: brak potwierdzenia wyszukiwania w Google." not in text
    assert "Odpowiedz modelu nie zostala potwierdzona aktualnymi zrodlami." not in text


class Engine:
    models = [MODEL]
    google_search = True
    search_router = None
    last_response_metadata = {"grounding": {"queries": 1, "chunks": 1}}

    def __init__(self, payload):
        self.answer = payload
        self.questions = []
        self.purposes = []

    def ask(self, question):
        self.questions.append(question)
        self.purposes.append(current_search_purpose())
        return self.answer


def generate(engine, name="Test issuer", symbol="AAA", asset_type="STOCK", isin=None,
             cadence="daily"):
    research = ManualInstrumentResearch(engine, {
        1: SimpleNamespace(
            id=1, symbol=symbol, name=name, asset_type=asset_type,
            currency="PLN", isin=isin,
        ),
    }, cadence=cadence)
    return research.generate(InstrumentGenerationInput(
        instrument_id=1, as_of=AS_OF,
        inclusions=(IncludedInstrument(instrument_id=1, included_reason="portfolio"),),
    ))


@pytest.mark.parametrize("isin,language,prompt_marker", [
    ("PL0000000001", "Polish", "Przygotuj po polsku"),
    ("IE0000000001", "English", "Research the instrument"),
    (None, "English", "Research the instrument"),
])
def test_daily_etf_prompt_language_uses_polish_isin(isin, language, prompt_marker):
    engine = Engine(content())
    generate(engine, asset_type="ETF", isin=isin)
    prompt = engine.questions[0]
    context = json.loads(prompt.rsplit("\n", 1)[1])["context"]

    assert prompt.startswith(prompt_marker)
    assert context["research_language"] == language
    assert context["period_start"] == "2026-10-16T00:00:00+02:00"
    assert context["today_start"] == "2026-10-17T00:00:00+02:00"
    assert context["period_end"] == "2026-10-17T17:00:00+02:00"
    assert context["as_of"] == context["period_end"]


def test_weekly_prompt_uses_english_research_and_polish_output():
    engine = Engine(content())
    research = ManualInstrumentResearch(engine, {
        1: SimpleNamespace(
            id=1, symbol="VWCE.DE", name="Vanguard", asset_type="ETF",
            currency="EUR", isin="IE0000000001",
        ),
    }, cadence="weekly")
    as_of = datetime(2026, 10, 18, 12, tzinfo=timezone.utc)
    result = research.generate(InstrumentGenerationInput(
        instrument_id=1, as_of=as_of,
        inclusions=(IncludedInstrument(instrument_id=1, included_reason="portfolio"),),
    ))
    prompt = engine.questions[0]
    context = json.loads(prompt.rsplit("\n", 1)[1])["context"]

    assert prompt.startswith("Research the instrument")
    assert "final report must be fluent Polish" in prompt
    assert context["period_start"].startswith("2026-10-12T00:00:00")
    assert context["period_end"] == "2026-10-18T14:00:00+02:00"
    assert context["next_week_start"].startswith("2026-10-19T00:00:00")
    assert context["next_week_end"].startswith("2026-10-26T00:00:00")
    assert result.title == "Raport tygodniowy Vanguard VWCE.DE"
    assert result.prompt_template_version == "manual-instrument-v1-weekly"
    assert engine.purposes == ["weekly_briefing"]


@pytest.mark.parametrize("name,label", [
    ("Apple Inc.", "Apple Inc. AAPL"),
    (" \tApple  Inc.\n", "Apple Inc. AAPL"),
    ("Apple\x00 Inc.", "Apple Inc. AAPL"),
    (None, "AAPL"),
    ("", "AAPL"),
    (" \t\n", "AAPL"),
    (" AAPL ", "AAPL"),
    ("aapl", "AAPL"),
])
def test_instrument_briefing_starts_with_name_then_ticker(name, label, caplog):
    with caplog.at_level("INFO", logger="eclipsis.ai.bot"):
        result = generate(Engine(content()), name=name, symbol="AAPL")
    assert result.title == f"Briefing {label}"
    assert result.rendered_markdown.splitlines()[0] == f"# Briefing {label}"
    assert format_ask_messages(result.rendered_markdown)[0].startswith(
        f"<b>Briefing {label}</b>\n"
    )
    assert result.payload.items[0].headline == f"Research: {label}"
    record = next(record for record in caplog.records if record.action == "research_start")
    assert record.levelname == "INFO"
    assert record.getMessage() == f"Instrument research started: {label}"
    assert record.context == {
        "instrument_id": 1, "symbol": "AAPL", "name": (
            "" if name is None else " ".join(name.replace("\x00", " ").split())
        ),
    }
    assert content() not in caplog.text


def test_instrument_name_is_literal_in_markdown_and_telegram():
    name = r'<b>Apple</b> & **Inc.** [link](https://example.com) `code` \ share'
    result = generate(Engine(content()), name=name, symbol="AAPL")
    heading = format_ask_messages(result.rendered_markdown)[0].split("\n", 1)[0]
    assert heading == f"<b>{escape('Briefing ' + name + ' AAPL')}</b>"
    assert result.title == f"Briefing {name} AAPL"
    assert r"\[link\]" in result.rendered_markdown.splitlines()[0]
    assert "<b>Apple</b>" not in heading
    assert "<a " not in heading


@pytest.mark.parametrize("name", [
    "Apple Inc.", '"' * 255, "&" * 255, "\\" * 255, "😀" * 255,
    ("<b>& **[issuer](https://example.com)** `\\ " * 10)[:255],
])
@pytest.mark.parametrize("symbol", ["AAPL", "ABCDEFGHIJKLMNOPQRST"])
def test_named_briefing_delivery_and_digest_keep_identity_and_limits(
    db, session_factory, name, symbol,
):
    db.add_all([
        Instrument(symbol=symbol, name=name, asset_type="STOCK", currency="USD"),
    ])
    add_ledger_holding(db, symbol, currency="USD")
    db.commit()
    answer = "Preserved research & < > 😀 " * 600
    result = run_manual_briefing(
        session_factory, lambda: Engine(answer), as_of=AS_OF, selection=symbol,
    )
    note = db.get(Briefing, result["note_ids"][0])
    title = f"Briefing {name} {symbol}"
    assert note.title == title
    assert note.rendered_markdown.startswith(f"# {escape_markdown(title)}\n")
    assert result["preview"].startswith("# Reczny briefing TESTOWY\n")
    assert f"# {escape_markdown(title)}\n" in result["preview"]
    digest = db.get(Briefing, result["daily_digest_id"])
    assert digest.payload["items"][0]["headline"] == f"Research: {name} {symbol}"

    messages = []
    assert deliver_manual_digest(session_factory, digest.id, messages.append) > 1

    class Parser(HTMLParser):
        def __init__(self):
            super().__init__()
            self.stack = []
            self.text = ""

        def handle_starttag(self, tag, attrs):
            assert tag == "b"
            self.stack.append(tag)

        def handle_endtag(self, tag):
            assert self.stack.pop() == tag

        def handle_data(self, data):
            self.text += data

    texts = []
    for message in messages:
        assert message.startswith(f"<b>{escape(title)}</b>\n")
        assert len(message.encode("utf-16-le")) // 2 <= 3900
        parser = Parser()
        parser.feed(message)
        assert not parser.stack
        texts.append(parser.text.removeprefix(title + "\n"))
    assert "".join(texts).count("Preserved research") == 600


def test_delivery_formats_briefing_layout_but_stores_raw_answer(db, session_factory):
    db.add_all([
        Instrument(symbol="AAPL", name="Apple", asset_type="STOCK", currency="USD"),
    ])
    add_ledger_holding(db, "AAPL", currency="USD")
    db.commit()
    answer = "AAPL spadł o 2%.\n\nRyzyka:\n* Status: krytyczne dane makro\n- Wysoka zmienność"
    result = run_manual_briefing(
        session_factory, lambda: Engine(answer), as_of=AS_OF, selection="AAPL",
    )
    messages = []
    assert deliver_manual_digest(session_factory, result["daily_digest_id"], messages.append) == 1
    assert messages[0].startswith("<b>Briefing Apple AAPL</b>\n")
    assert "<b>⚠️ Ryzyka / Uwagi</b>" in messages[0]
    assert "⚠️ <b>Status:</b> <b>krytyczne</b> dane makro\n⚠️ Wysoka zmienność" in messages[0]
    assert "• " not in messages[0]
    assert db.get(Briefing, result["note_ids"][0]).rendered_markdown.endswith(answer)


def test_daily_and_weekly_digest_render_instrument_names_as_literal_data(db, session_factory):
    name = 'Apple & **[issuer](https://example.com)** <b>`'
    db.add_all([
        Instrument(symbol="AAPL", name=name, asset_type="STOCK", currency="USD"),
    ])
    add_ledger_holding(db, "AAPL", currency="USD")
    db.commit()
    run_manual_briefing(session_factory, lambda: Engine(content()), as_of=AS_OF)
    pipeline = BriefingPipeline(BriefingRepository(db))
    for assemble, title in (
        (pipeline.assemble_daily, "Daily digest"),
        (pipeline.assemble_weekly, "Weekly digest"),
    ):
        digest = assemble(start=AS_OF, end=AS_OF + timedelta(days=1))
        assert digest.title == title
        rendered = "\n".join(format_ask_messages(digest.rendered_markdown))
        assert rendered.startswith(f"<b>{title}</b>")
        assert escape(f"Research: {name} AAPL") in rendered
        assert "<a " not in rendered
        assert "<b>`" not in rendered


def test_manual_research_is_one_call_partial_and_retains_sources():
    engine = Engine(content())
    result = generate(engine)
    assert len(engine.questions) == 1
    assert engine.purposes == ["daily_briefing"]
    assert result.status == "partial"
    assert result.model_name == MODEL
    assert "https://example.com/report" in result.rendered_markdown
    assert "quantity" not in engine.questions[0]
    assert "avg_purchase_price" not in engine.questions[0]


def test_manual_research_accepts_plain_text_without_json_schema_or_extra_ai():
    engine = Engine("Ordinary prose, not JSON")
    result = generate(engine)
    assert "Ordinary prose, not JSON" in result.rendered_markdown
    data = json.loads(engine.questions[0].rsplit("\n", 1)[1])
    assert set(data) == {"context"}
    assert "model_json_schema" not in engine.questions[0]
    assert result.payload.items[0].instrument_id == 1
    assert len(engine.questions) == 1


def test_daily_prompt_config_is_editable_and_reloaded(monkeypatch, tmp_path):
    path = tmp_path / "prompts.toml"
    monkeypatch.setenv("ECLIPSIS_PROMPTS_FILE", str(path))
    engine = Engine("Answer")
    for label in ("First research", "Changed research"):
        path.write_text('[prompts]\ndaily_research = "' + label + '\\n$context_json"\n', encoding="utf-8")
        generate(engine)
    assert engine.questions[0].startswith("First research\n")
    assert engine.questions[1].startswith("Changed research\n")
    assert json.loads(engine.questions[1].rsplit("\n", 1)[1])["context"]["symbol"] == "AAA"


def test_daily_prompt_defaults_to_new_version_and_can_restore_old(monkeypatch, tmp_path):
    import tomllib

    from services.llm.prompts import PROJECT_ROOT, render_prompt

    configurations = [
        tomllib.loads((PROJECT_ROOT / "config" / filename).read_text(encoding="utf-8"))["prompts"]
        for filename in ("prompts.toml", "prompts_old.toml")
    ]
    shared_prompts = {
        "gemini_request", "daily_research", "daily_research_en",
        "weekly_research", "weekly_research_en",
    }
    assert set(configurations[1]) == shared_prompts
    assert set(configurations[0]) == shared_prompts | {"daily_research_legacy"}
    assert configurations[0]["gemini_request"] == configurations[1]["gemini_request"]
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("ECLIPSIS_PROMPTS_FILE", raising=False)
    engine = Engine("Answer")
    for configuration, path in zip(
        configurations, (None, "config/prompts_old.toml"),
    ):
        if path:
            monkeypatch.setenv("ECLIPSIS_PROMPTS_FILE", path)
        generate(engine)
        context_json = engine.questions[-1].rsplit("\n", 1)[1]
        assert json.loads(context_json)["context"]["symbol"] == "AAA"
        assert engine.questions[-1] == configuration["daily_research"].replace(
            "$context_json", context_json,
        )
        assert render_prompt(
            "gemini_request", current_date="2026-10-26", question="Question",
        ) == configuration["gemini_request"].replace(
            "$current_date", "2026-10-26",
        ).replace("$question", "Question")
    assert "CO WYDARZYŁO SIĘ DZIŚ" in engine.questions[0]
    assert "SYMBOL | DATA | NAJWAŻNIEJSZY WNIOSEK" in engine.questions[0]
    assert engine.questions[0] != engine.questions[1]


def test_manual_research_preserves_raw_answer_and_labels_unconfirmed_search():
    engine = Engine("Unverified answer")
    engine.last_response_metadata = None
    captured = []
    research = ManualInstrumentResearch(engine, {
        1: SimpleNamespace(id=1, symbol="AAA", name="Test", asset_type="STOCK", currency="PLN"),
    }, answer_sink=lambda instrument_id, answer: captured.append((instrument_id, answer)))
    result = research.generate(InstrumentGenerationInput(
        instrument_id=1, as_of=AS_OF,
        inclusions=(IncludedInstrument(instrument_id=1, included_reason="portfolio"),),
    ))
    assert captured == [(1, "Unverified answer")]
    assert result.summary == "Unverified answer"
    assert result.payload.items[0].item_type == "research_unconfirmed"
    assert result.payload.items[0].fact_summary == "Unverified answer"
    assert len(engine.questions) == 1


@pytest.mark.parametrize("confirmed", [False, True])
@pytest.mark.parametrize("answer", [
    "  Research text\n with\twhitespace.  ",
    "Research text\n" * 20,
    "A" * 1800,
    "B" * 1801,
])
def test_manual_research_outputs_actual_text_without_removed_notices(confirmed, answer):
    engine = Engine(answer)
    if not confirmed:
        engine.last_response_metadata = None
    result = generate(engine)
    normalized_answer = answer.strip()
    summary = " ".join(normalized_answer.split())[:160]
    excerpt = (normalized_answer if len(normalized_answer) <= 1800
               else normalized_answer[:1750] + " [Pelny tekst w zapisanej notatce.]")
    assert result.summary == summary
    assert result.payload.summary_bullets == (summary,)
    assert result.payload.items[0].fact_summary == excerpt
    assert result.payload.items[0].item_type == (
        "research_text" if confirmed else "research_unconfirmed"
    )
    assert result.rendered_markdown.endswith(normalized_answer)
    assert ("Google Search:" in result.rendered_markdown) is confirmed
    for text in (result.summary, *result.payload.summary_bullets,
                 result.payload.items[0].fact_summary, result.rendered_markdown):
        assert_no_removed_notices(text)


@pytest.mark.parametrize("metadata", [
    None, {}, {"grounding": {}}, {"grounding": {"queries": 0, "chunks": 1}},
    {"grounding": {"queries": 1, "chunks": 0}},
    {"grounding": {"queries": True, "chunks": 1}},
])
def test_manual_research_omits_search_status_when_unconfirmed_without_retry(metadata):
    engine = Engine(content())
    engine.last_response_metadata = metadata
    result = generate(engine)
    assert "Google Search:" not in result.rendered_markdown
    assert result.summary == content()
    assert result.payload.items[0].item_type == "research_unconfirmed"
    assert_no_removed_notices(result.rendered_markdown)
    assert result.status == "partial"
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
    (datetime(2026, 3, 29, 12, tzinfo=timezone.utc), 37),
    (datetime(2026, 10, 25, 12, tzinfo=timezone.utc), 38),
])
def test_daily_window_covers_yesterday_and_today_through_as_of_in_warsaw(date, expected_hours):
    start, end = research_window(date)
    assert (end.astimezone(timezone.utc) - start.astimezone(timezone.utc)).total_seconds() == expected_hours * 3600
    assert start.date() == end.date() - timedelta(days=1)
    assert end.astimezone(timezone.utc) == date


def test_weekly_window_covers_current_iso_week_and_the_next_week():
    as_of = datetime(2026, 3, 29, 12, tzinfo=timezone.utc)
    start, end, next_start, next_end = weekly_research_window(as_of)

    assert (start.year, start.month, start.day) == (2026, 3, 23)
    assert (end.year, end.month, end.day) == (2026, 3, 29)
    assert (next_start.year, next_start.month, next_start.day) == (2026, 3, 30)
    assert (next_end.year, next_end.month, next_end.day) == (2026, 4, 6)
    assert (next_end.astimezone(timezone.utc) - next_start.astimezone(timezone.utc)).total_seconds() == 7 * 24 * 3600


def seed_targets(db, same_symbol=False):
    add_ledger_holding(db, "AAA", 136, "38.99")
    db.add(WatchedInstrument(symbol="AAA" if same_symbol else "BBB"))
    db.commit()


class ResearchEngine(Engine):
    def ask(self, question):
        self.questions.append(question)
        context = json.loads(question.rsplit("\n", 1)[1])["context"]
        return f"Research for {context['symbol']}. Source: https://example.com/report"


def test_manual_preview_is_read_only_and_reports_missing_catalog(db):
    seed_targets(db)
    assert inspect_targets(db) == [
        {"symbol": "AAA", "reasons": ["portfolio"], "instrument_id": None},
        {"symbol": "BBB", "reasons": ["watchlist"], "instrument_id": None},
    ]
    assert not db.scalars(select(Instrument)).all()


@pytest.mark.parametrize("source_symbol,catalog_symbol,asset_type,currency", [
    ("100D.UK", "100D.L", "ETF", "GBP"),
    ("ETFBDIVPL.PL", "ETFBDIVPL.WA", "ETF", "PLN"),
    ("ETFBW20TR.PL", "ETFBW20TR.WA", "ETF", "PLN"),
    ("PKOBP", "PKO.WA", "STOCK", "PLN"),
    ("PZU", "PZU.WA", "STOCK", "PLN"),
    ("X7PS.DE", "X7PS.MI", "ETF", "EUR"),
])
def test_inspect_targets_resolves_registered_symbol_aliases(
    db, source_symbol, catalog_symbol, asset_type, currency,
):
    instrument = Instrument(
        symbol=catalog_symbol, name=catalog_symbol, asset_type=asset_type, currency=currency,
    )
    db.add(instrument)
    add_ledger_holding(db, source_symbol)
    db.commit()

    target, = inspect_targets(db, selection="portfolio")

    assert target == {
        "symbol": source_symbol, "reasons": ["portfolio"], "instrument_id": instrument.id,
    }


@pytest.mark.parametrize("cadence", ["daily", "weekly"])
def test_manual_run_researches_alias_with_catalog_instrument(db, session_factory, cadence):
    db.add(Instrument(symbol="100D.L", name="FTSE 100 ETF", asset_type="ETF", currency="GBP"))
    add_ledger_holding(db, "100D.UK", currency="GBP")
    db.commit()
    engine = ResearchEngine(content())

    result = run_manual_briefing(
        session_factory, lambda: engine, as_of=AS_OF, selection="portfolio", cadence=cadence,
    )

    assert result["targets"][0]["symbol"] == "100D.UK"
    assert len(engine.questions) == 1
    assert json.loads(engine.questions[0].rsplit("\n", 1)[1])["context"]["symbol"] == "100D.L"


def test_manual_run_records_two_notes_and_digest_without_portfolio_mutation(db, session_factory):
    seed_targets(db)
    fake = ResearchEngine(content())
    result = run_manual_briefing(session_factory, lambda: fake, as_of=AS_OF,
                                 registrations={"AAA": ("STOCK", "PLN"), "BBB": ("ETF", "EUR")})
    assert result["preview"].splitlines()[1] == "Dane do: 2026-10-17 17:00 CEST"
    assert len(fake.questions) == 2
    assert len(result["note_ids"]) == 2
    assert result["status"] == "partial"
    assert "https://example.com/report" in result["preview"]
    db.expire_all()
    assert db.scalar(select(PortfolioLedgerEvent.quantity)) == 136
    assert str(db.scalar(select(PortfolioLedgerEvent.unit_price))) == "38.99000000"
    assert db.scalar(select(WatchedInstrument.symbol)) == "BBB"
    digest = db.get(Briefing, result["daily_digest_id"])
    assert set(digest.payload["source_briefing_ids"]) == set(result["note_ids"])
    assert len(db.scalars(select(Briefing)).all()) == 3
    with pytest.raises(ValueError, match="already exist"):
        run_manual_briefing(session_factory, lambda: fake, as_of=AS_OF)
    assert len(fake.questions) == 2


def test_manual_weekly_run_persists_and_delivers_weekly_digest(db, session_factory):
    db.add(Instrument(
        symbol="AAA", name="Polish ETF", isin="PL0000000001",
        asset_type="ETF", currency="PLN",
    ))
    add_ledger_holding(db, "AAA")
    db.commit()
    engine = Engine(content())

    result = run_manual_briefing(
        session_factory, lambda: engine, as_of=AS_OF, cadence="weekly",
    )
    note = db.get(Briefing, result["note_ids"][0])
    digest = db.get(Briefing, result["digest_id"])

    assert result["cadence"] == "weekly"
    assert result["daily_digest_id"] is None
    assert note.prompt_template_version == "manual-instrument-v1-weekly"
    assert digest.report_type == "weekly_digest"
    assert digest.prompt_template_version == "manual-weekly-digest-v1-per-instrument"
    assert digest.payload["source_briefing_ids"] == [note.id]
    assert engine.purposes == ["weekly_briefing"]

    messages = []
    assert deliver_manual_digest(session_factory, digest.id, messages.append) == 1
    assert messages[0].startswith("<b>Raport tygodniowy Polish ETF AAA</b>\n")
    db.expire_all()
    assert db.get(Briefing, digest.id).delivery_status == "sent"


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


def test_manual_run_full_selection_allows_empty_watchlist(db, session_factory):
    add_ledger_holding(db, "AAA")
    db.commit()
    fake = ResearchEngine(content())
    result = run_manual_briefing(session_factory, lambda: fake, as_of=AS_OF,
                                 registrations={"AAA": ("STOCK", "PLN")})
    assert len(result["note_ids"]) == len(fake.questions) == 1


@pytest.mark.parametrize("selection,expected", [
    (None, [("AAA", ["portfolio"]), ("CCC", ["portfolio", "watchlist"]), ("BBB", ["watchlist"])]),
    ("PORTFOLIO", [("AAA", ["portfolio"]), ("CCC", ["portfolio"])]),
    ("watchlist", [("BBB", ["watchlist"]), ("CCC", ["watchlist"])]),
    ("ccc", [("CCC", ["portfolio", "watchlist"])]),
])
def test_manual_selection_supports_multiple_entries_and_exact_scopes(db, selection, expected):
    seed_targets(db)
    db.add_all([
        WatchedInstrument(symbol="CCC"),
    ])
    add_ledger_holding(db, "CCC")
    db.commit()
    targets = inspect_targets(db, selection=selection)
    assert [(target["symbol"], target["reasons"]) for target in targets] == expected
    assert not db.scalars(select(Instrument)).all()


@pytest.mark.parametrize("selection,expected,scope", [
    ("portfolio", ["AAA"], "portfolio"),
    ("watchlist", ["BBB"], "watchlist"),
    ("aaa", ["AAA"], "portfolio_watchlist"),
])
def test_manual_scoped_run_only_researches_and_delivers_selected_instruments(
    db, session_factory, selection, expected, scope,
):
    seed_targets(db)
    fake = ResearchEngine(content())
    result = run_manual_briefing(
        session_factory, lambda: fake, as_of=AS_OF, selection=selection,
        registrations={symbol: ("STOCK", "PLN") for symbol in expected},
    )
    contexts = [json.loads(question.rsplit("\n", 1)[1])["context"] for question in fake.questions]
    assert [context["symbol"] for context in contexts] == expected
    assert [target["symbol"] for target in result["targets"]] == expected
    assert len(result["note_ids"]) == len(expected)
    messages = []
    assert deliver_manual_digest(session_factory, result["daily_digest_id"], messages.append) == len(expected)
    assert all(symbol in message for symbol, message in zip(expected, messages))
    db.expire_all()
    assert db.get(Briefing, result["daily_digest_id"]).scope_type == scope
    assert {row.symbol for row in db.scalars(select(Instrument))} == set(expected)
    assert db.scalar(select(PortfolioLedgerEvent.quantity).where(
        PortfolioLedgerEvent.symbol == "AAA"
    )) == 136
    assert db.scalar(select(WatchedInstrument.symbol)) == "BBB"


def test_manual_full_run_researches_every_unique_symbol_once(db, session_factory):
    seed_targets(db)
    db.add_all([
        WatchedInstrument(symbol="CCC"),
    ])
    add_ledger_holding(db, "CCC")
    db.commit()
    fake = ResearchEngine(content())
    result = run_manual_briefing(
        session_factory, lambda: fake, as_of=AS_OF,
        registrations={symbol: ("STOCK", "PLN") for symbol in ("AAA", "BBB", "CCC")},
    )
    assert [target["symbol"] for target in result["targets"]] == ["AAA", "CCC", "BBB"]
    assert result["targets"][1]["reasons"] == ["portfolio", "watchlist"]
    assert len(fake.questions) == len(result["note_ids"]) == 3


def test_manual_ticker_deduplicates_both_memberships(db, session_factory):
    seed_targets(db, same_symbol=True)
    fake = ResearchEngine(content())
    result = run_manual_briefing(
        session_factory, lambda: fake, as_of=AS_OF, selection="aaa",
        registrations={"AAA": ("STOCK", "PLN")},
    )
    assert len(fake.questions) == len(result["note_ids"]) == 1
    assert result["targets"][0]["reasons"] == ["portfolio", "watchlist"]


@pytest.mark.parametrize("selection", ["portfolio", "watchlist", "AAA"])
def test_manual_budget_preflight_counts_only_selected_targets(
    monkeypatch, db, session_factory, selection,
):
    seed_targets(db)
    monkeypatch.setenv("GEMINI_SEARCH_30D_LIMIT", "32")
    monkeypatch.setenv("GEMINI_SEARCH_RESERVATION", "32")
    fake = ResearchEngine(content())
    result = run_manual_briefing(
        session_factory, lambda: fake, as_of=AS_OF, selection=selection,
        registrations={"BBB" if selection == "watchlist" else "AAA": ("STOCK", "PLN")},
    )
    assert len(fake.questions) == len(result["note_ids"]) == 1


@pytest.mark.parametrize("selected_scope_changed", [False, True])
def test_manual_membership_recheck_uses_the_same_selection(
    db, session_factory, selected_scope_changed,
):
    seed_targets(db)

    class MutatingResearch(ResearchEngine):
        def ask(self, question):
            with session_factory() as session:
                session.add(PortfolioLedgerEvent(
                    event_type="BUY", symbol="CCC", broker="MBANK",
                    account_type="STANDARD", quantity=1, unit_price=1,
                    currency="PLN", fx_rate_to_base=1,
                    occurred_at=AS_OF.replace(tzinfo=None),
                ) if selected_scope_changed else WatchedInstrument(symbol="CCC"))
                session.commit()
            return super().ask(question)

    def run():
        return run_manual_briefing(
            session_factory, lambda: MutatingResearch(content()), as_of=AS_OF,
            selection="portfolio", registrations={"AAA": ("STOCK", "PLN")},
        )

    if selected_scope_changed:
        with pytest.raises(ValueError, match="membership changed"):
            run()
    else:
        assert len(run()["note_ids"]) == 1


@pytest.mark.parametrize("selection", [None, "portfolio", "watchlist"])
def test_manual_empty_selection_blocks_before_engine_creation(db, session_factory, selection):
    def unexpected():
        pytest.fail("Engine must not be constructed")

    with pytest.raises(ValueError, match="No instruments selected"):
        run_manual_briefing(session_factory, unexpected, as_of=AS_OF, selection=selection)
    assert not db.scalars(select(Briefing)).all()


@pytest.mark.parametrize("selection", ["AAA", "watchlist"])
def test_manual_empty_requested_scope_is_not_replaced_by_other_scope(db, session_factory, selection):
    add_ledger_holding(db, "BBB")
    db.commit()
    with pytest.raises(ValueError, match="Missing catalog|No instruments selected"):
        run_manual_briefing(session_factory, lambda: pytest.fail("No generation"),
                            as_of=AS_OF, selection=selection)


@pytest.mark.parametrize("symbol,catalog,message", [
    ("UNKNOWN", False, "Missing catalog"),
    ("AAA", True, "add to /portfolio or /watchlist first"),
    ("AAA!", False, "Invalid daily symbol"),
    ("A" * 21, False, "Invalid daily symbol"),
])
def test_manual_ticker_errors_are_explicit_and_block_before_generation(
    db, session_factory, symbol, catalog, message,
):
    if catalog:
        db.add(Instrument(symbol=symbol, name="Known", asset_type="STOCK", currency="PLN"))
        db.commit()
    with pytest.raises(ValueError, match=message):
        run_manual_briefing(session_factory, lambda: pytest.fail("No generation"),
                            as_of=AS_OF, selection=symbol)
    assert not db.scalars(select(Briefing)).all()
    assert not db.scalars(select(PortfolioLedgerEvent)).all()
    assert not db.scalars(select(WatchedInstrument)).all()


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
        assert deliver_manual_digest(session_factory, result["daily_digest_id"], send) == 2
    db.expire_all()
    assert db.get(Briefing, result["daily_digest_id"]).delivery_status == ("unknown" if fail else "sent")
    previous_calls = len(calls)
    with pytest.raises(ValueError, match="already attempted"):
        deliver_manual_digest(session_factory, result["daily_digest_id"], send)
    assert len(calls) == previous_calls
    if not fail:
        assert "AAA" in calls[0] and "BBB" not in calls[0]
        assert "BBB" in calls[1] and "AAA" not in calls[1]
        assert all(db.get(Briefing, note_id).delivery_status == "sent" for note_id in result["note_ids"])


def test_missing_search_for_first_instrument_does_not_block_second_or_delivery(db, session_factory):
    seed_targets(db)

    class MixedSearch(ResearchEngine):
        def ask(self, question):
            answer = super().ask(question)
            self.last_response_metadata = {"grounding": (
                {} if len(self.questions) == 1 else {"queries": 1, "chunks": 2}
            )}
            return answer

    fake = MixedSearch(content())
    result = run_manual_briefing(session_factory, lambda: fake, as_of=AS_OF,
                                 registrations={"AAA": ("STOCK", "PLN"), "BBB": ("ETF", "EUR")})
    messages = []
    assert deliver_manual_digest(session_factory, result["daily_digest_id"], messages.append) == 2
    assert len(fake.questions) == 2
    assert "AAA" in messages[0] and "Google Search:" not in messages[0]
    assert "BBB" in messages[1] and "Google Search:" in messages[1]
    for text in (*messages, result["preview"]):
        assert_no_removed_notices(text)
    db.expire_all()
    first = db.get(Briefing, result["note_ids"][0])
    assert first.summary == "Research for AAA. Source: https://example.com/report"
    assert first.payload["summary_bullets"] == [first.summary]
    assert first.payload["items"][0]["item_type"] == "research_unconfirmed"


def test_failed_second_telegram_send_does_not_erase_first_delivery(db, session_factory):
    seed_targets(db)
    result = run_manual_briefing(session_factory, lambda: ResearchEngine(content()), as_of=AS_OF,
                                 registrations={"AAA": ("STOCK", "PLN"), "BBB": ("ETF", "EUR")})
    messages = []

    def send(message):
        messages.append(message)
        if len(messages) == 2:
            raise TimeoutError("fixture")

    with pytest.raises(TimeoutError):
        deliver_manual_digest(session_factory, result["daily_digest_id"], send)
    db.expire_all()
    assert db.get(Briefing, result["note_ids"][0]).delivery_status == "sent"
    assert db.get(Briefing, result["note_ids"][1]).delivery_status == "unknown"
    assert db.get(Briefing, result["daily_digest_id"]).delivery_status == "unknown"


@pytest.mark.parametrize("answer", [None, "", "   "])
def test_empty_research_is_not_presented_as_a_report(answer):
    engine = Engine(answer)
    with pytest.raises(ServiceError, match="no text"):
        generate(engine)
    assert len(engine.questions) == 1


def test_long_unconfirmed_research_preserves_full_text_without_notices_on_any_part(db, session_factory):
    seed_targets(db, same_symbol=True)

    class LongResearch(Engine):
        last_response_metadata = None

    answer = "Preserved untrusted text " * 500
    fake = LongResearch(answer)
    result = run_manual_briefing(session_factory, lambda: fake, as_of=AS_OF,
                                 registrations={"AAA": ("STOCK", "PLN")})
    messages = []
    assert deliver_manual_digest(session_factory, result["daily_digest_id"], messages.append) > 1
    for message in messages:
        assert_no_removed_notices(message)
        assert "Google Search:" not in message
    assert all("AAA" in message for message in messages)
    assert all(len(message.encode("utf-16-le")) // 2 <= 3900 for message in messages)
    assert answer.strip() in result["preview"]
    db.expire_all()
    note = db.get(Briefing, result["note_ids"][0])
    assert note.payload["items"][0]["fact_summary"] == answer.strip()[:1750] + " [Pelny tekst w zapisanej notatce.]"