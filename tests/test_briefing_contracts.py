from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from pydantic import ValidationError

from briefing.conversation_memory_manager import ConversationMemoryManager
from briefing.daily_brief_generator import DailyBriefGenerator
from briefing.llm_analyst_service import LLMAnalystService
from briefing.portfolio_context_builder import PortfolioContextBuilder
from briefing.schemas import (
    AnalystContext,
    AnalystResponse,
    BriefInput,
    BriefOutput,
    BriefSection,
    ConversationMemorySummary,
    Exposure,
    MarketEvent,
    MemoryScope,
    PortfolioSnapshot,
    RelevantMarketEvent,
    ThesisRecord,
    UserPreferences,
    WatchlistSnapshot,
)


AS_OF = datetime(2026, 10, 7, 5, 0, tzinfo=timezone.utc)
SCOPE = MemoryScope(user_id=1, conversation_id=2)


@pytest.fixture
def context():
    return AnalystContext(
        mode="daily_brief",
        as_of=AS_OF,
        portfolio_snapshot=PortfolioSnapshot(
            snapshot_id=1,
            as_of=AS_OF,
            base_currency="PLN",
            exposures=(
                Exposure(
                    instrument_id=2,
                    parent_instrument_id=1,
                    weight=Decimal("0.0325"),
                    as_of=AS_OF,
                    source="holdings_snapshot:1",
                ),
            ),
            warnings=("ETF top holdings only",),
        ),
        watchlist_snapshot=WatchlistSnapshot(as_of=AS_OF, instrument_ids=(3,)),
        relevant_market_events=(
            RelevantMarketEvent(
                event=MarketEvent(
                    event_id=1,
                    event_type="earnings",
                    title="Scheduled earnings",
                    facts="Results not yet published",
                    instrument_ids=(2,),
                    event_date=date(2026, 10, 7),
                    event_timezone="America/New_York",
                    fetched_at=AS_OF,
                    source="calendar:1",
                    status="scheduled",
                    data_status="partial",
                ),
                relevance_score=Decimal("0.8"),
                relevance_reason="Indirect ETF exposure",
            ),
        ),
        conversation_summary=ConversationMemorySummary(
            scope=SCOPE,
            summary="Focus on ETF exposure, not accounting.",
            as_of=AS_OF,
            expires_at=AS_OF + timedelta(days=7),
        ),
        stored_theses=(
            ThesisRecord(
                thesis_id=1,
                scope=SCOPE,
                statement="Tech concentration may be a risk.",
                author="llm",
                source_refs=("report:1",),
                created_at=AS_OF,
                review_after=AS_OF + timedelta(days=7),
                expires_at=AS_OF + timedelta(days=90),
            ),
        ),
    )


def test_context_round_trip_preserves_precision_provenance_and_missing_time(context):
    encoded = context.model_dump_json()
    restored = AnalystContext.model_validate_json(encoded)

    assert restored == context
    assert '"weight":"0.0325"' in encoded
    assert restored.portfolio_snapshot.exposures[0].parent_instrument_id == 1
    assert restored.portfolio_snapshot.warnings == ("ETF top holdings only",)
    assert restored.relevant_market_events[0].event.event_at is None
    assert restored.stored_theses[0].scope == SCOPE
    assert restored.user_preferences.language == "pl"


@pytest.mark.parametrize("mode", ["contextual_qa", "thesis_comparison"])
def test_context_supports_question_and_thesis_modes(mode):
    context = AnalystContext(
        mode=mode, as_of=AS_OF, question="Does this change the previous thesis?"
    )
    assert context.question
    assert context.portfolio_snapshot is None
    assert context.stored_theses == ()


@pytest.mark.parametrize("weight", ["-0.1", "1.01", "NaN", "Infinity"])
def test_exposure_rejects_invalid_weights(weight):
    with pytest.raises(ValidationError):
        Exposure(
            instrument_id=1, weight=weight, as_of=AS_OF, source="holdings:1"
        )


def test_context_rejects_naive_timestamp_and_unknown_fields():
    with pytest.raises(ValidationError):
        AnalystContext(mode="daily_brief", as_of=AS_OF.replace(tzinfo=None))
    with pytest.raises(ValidationError):
        AnalystContext(mode="daily_brief", as_of=AS_OF, execute_action="buy")


def test_context_is_read_only_and_preferences_have_independent_defaults():
    first = AnalystContext(mode="daily_brief", as_of=AS_OF)
    second = AnalystContext(mode="daily_brief", as_of=AS_OF)
    assert first.user_preferences is not second.user_preferences
    with pytest.raises(ValidationError):
        first.mode = "contextual_qa"
    with pytest.raises(ValidationError):
        UserPreferences(max_events=0)


def test_thesis_can_have_explicit_user_wide_scope(context):
    user_scope = MemoryScope(user_id=1, conversation_id=None)
    fields = context.stored_theses[0].model_dump()
    fields["scope"] = user_scope
    thesis = ThesisRecord.model_validate(fields)

    assert ThesisRecord.model_validate_json(thesis.model_dump_json()).scope == user_scope
    assert thesis.scope != SCOPE
    with pytest.raises(ValidationError):
        MemoryScope(user_id=1)
    with pytest.raises(ValidationError):
        MemoryScope(user_id=1, conversation_id=0)


def test_brief_output_preserves_fallback_and_separates_facts_from_interpretation():
    output = BriefOutput(
        report_date=AS_OF.date(),
        data_as_of=AS_OF,
        generated_at=AS_OF,
        status="fallback",
        analysis=AnalystResponse(
            sections=(
                BriefSection(
                    key="today", facts="Earnings scheduled.", event_ids=(1,)
                ),
            )
        ),
        telegram_messages=("LLM unavailable; scheduled earnings only.",),
        warnings=("Interpretation unavailable",),
    )
    assert BriefOutput.model_validate_json(output.model_dump_json()) == output
    assert output.analysis.sections[0].interpretation == ""


@pytest.mark.parametrize("messages", [(), ("",), ("a" * 3501,), ("a", "b", "c")])
def test_brief_output_rejects_invalid_message_lengths(messages):
    with pytest.raises(ValidationError):
        BriefOutput(
            report_date=AS_OF.date(),
            data_as_of=AS_OF,
            generated_at=AS_OF,
            status="ready",
            analysis=AnalystResponse(sections=()),
            telegram_messages=messages,
        )


def test_services_fail_explicitly_without_integration(context):
    brief_input = BriefInput(
        report_date=AS_OF.date(), data_as_of=AS_OF, context=context
    )
    memory = ConversationMemoryManager()
    calls = (
        lambda: DailyBriefGenerator().generate(brief_input),
        lambda: PortfolioContextBuilder().build(
            scope=SCOPE, available_context=context
        ),
        lambda: LLMAnalystService().analyze(context),
        lambda: memory.load_summary(scope=SCOPE, as_of=AS_OF),
        lambda: memory.load_theses(scope=SCOPE, as_of=AS_OF),
        lambda: memory.store_thesis(scope=SCOPE, thesis=context.stored_theses[0]),
        lambda: memory.forget(scope=SCOPE),
    )
    for call in calls:
        with pytest.raises(NotImplementedError, match="not implemented"):
            call()
