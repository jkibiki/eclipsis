from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from pydantic import ValidationError
from sqlalchemy import select

from briefing.pipeline import BriefingPipeline
from briefing.repository import BriefingRepository
from briefing.storage_schemas import (
    BriefingDraft,
    BriefingItem,
    BriefingPayload,
    BriefingScope,
    GeneratedBriefing,
    IncludedInstrument,
    InstrumentGenerationInput,
    PreviousDailyDigestContext,
    PreviousInstrumentBriefingContext,
)
from models import Briefing, Instrument


AS_OF = datetime(2026, 10, 16, 20, tzinfo=timezone.utc)


@pytest.fixture
def repository(db):
    db.add_all([
        Instrument(id=1, symbol="AAA", name="First", asset_type="STOCK"),
        Instrument(id=2, symbol="BBB", name="Second", asset_type="ETF"),
    ])
    db.commit()
    return BriefingRepository(db)


def item(key="aaa:earnings", **overrides):
    return BriefingItem(**{
        "item_key": key, "instrument_id": 1, "item_type": "earnings",
        "headline": "Results published", "fact_summary": "Revenue increased.",
        "importance": "high", "novelty": "new", "confidence": "0.8",
        "source_refs": ("filing:123",), "event_at": AS_OF, **overrides,
    })


def draft(report_type="instrument_note", instrument_id=1, **overrides):
    scope = BriefingScope(
        scope_type="instrument", instrument_id=instrument_id
    ) if report_type == "instrument_note" else BriefingScope(
        scope_type="portfolio_watchlist"
    )
    return BriefingDraft(**{
        "report_type": report_type, "scope": scope, "as_of": AS_OF,
        "title": "Stored report", "summary": "Revenue increased.",
        "rendered_markdown": "# Results\nRevenue increased.",
        "payload": BriefingPayload(
            summary_bullets=("Revenue increased.",),
            items=(item(instrument_id=instrument_id),),
        ),
        "instruments": (
            IncludedInstrument(
                instrument_id=instrument_id, included_reason="portfolio",
                position_weight=Decimal("0.1234567890"),
            ),
            IncludedInstrument(instrument_id=instrument_id, included_reason="watchlist"),
        ),
        **overrides,
    })


@pytest.mark.parametrize("report_type", ["instrument_note", "daily_digest", "weekly_digest"])
def test_artifacts_persist_with_audit_metadata_and_inclusions(repository, db, report_type):
    data = draft(
        report_type, model_name="test-model", prompt_template_version="v1",
        delivery_channel="telegram", delivery_status="sent", sent_at=AS_OF,
    )
    record = getattr(repository, f"save_{report_type}")(data)
    record_id = record.id
    db.commit()
    db.expunge_all()
    stored = db.get(Briefing, record_id)

    assert stored.report_type == report_type
    assert stored.title == data.title
    assert stored.summary == data.summary
    assert stored.rendered_markdown == data.rendered_markdown
    assert stored.as_of == AS_OF.replace(tzinfo=None)
    assert stored.generated_at is not None
    assert stored.status == "ready"
    assert BriefingPayload.model_validate(stored.payload) == data.payload
    assert stored.model_name == "test-model"
    assert stored.prompt_template_version == "v1"
    assert (stored.delivery_channel, stored.delivery_status) == ("telegram", "sent")
    assert stored.sent_at == AS_OF.replace(tzinfo=None)
    assert stored.previous_briefing_id is None
    inclusions = repository.inclusions([record_id])
    assert {i.included_reason for i in inclusions} == {"portfolio", "watchlist"}
    assert inclusions[0].position_weight == Decimal("0.1234567890")


def test_previous_lookup_is_temporal_scoped_and_append_only(repository, db):
    old = repository.save(draft(as_of=AS_OF - timedelta(days=2)))
    newer = repository.save(draft(as_of=AS_OF - timedelta(days=1)))
    retry = repository.save(draft(as_of=newer.as_of.replace(tzinfo=timezone.utc)))
    repository.save(draft(instrument_id=2))
    repository.save(draft("daily_digest"))
    repository.save(draft("weekly_digest"))
    repository.save(draft(status="failed"))
    repository.save(draft(as_of=AS_OF + timedelta(days=1)))
    result = repository.latest_previous(
        "instrument_note", draft().scope, before=AS_OF + timedelta(hours=1)
    )

    assert result.id == retry.id
    assert newer.previous_briefing_id == old.id
    assert retry.previous_briefing_id == old.id
    assert old.previous_briefing_id is None
    assert old.summary == "Revenue increased."
    assert len(list(db.scalars(select(Briefing)))) == 8
    assert repository.latest_previous(
        "daily_digest", BriefingScope(scope_type="portfolio"), before=AS_OF
    ) is None


def test_compact_context_is_bounded_structured_and_has_no_markdown(repository):
    payload = BriefingPayload(
        summary_bullets=tuple("x" * 160 for _ in range(5)),
        items=tuple(item(f"aaa:{n}", is_active=n != 0) for n in range(15)),
    )
    record = repository.save(draft(payload=payload, rendered_markdown="PRIVATE FULL TEXT"))
    context = repository.previous_context(
        "instrument_note", draft().scope, before=AS_OF + timedelta(days=1)
    )

    assert isinstance(context, PreviousInstrumentBriefingContext)
    assert context.briefing_id == record.id
    assert len(context.summary_bullets) == 5
    assert context.active_item_keys == tuple(f"aaa:{n}" for n in range(1, 11))
    assert context.as_of == AS_OF
    assert "PRIVATE FULL TEXT" not in context.model_dump_json()
    assert "rendered_markdown" not in type(context).model_fields


def test_daily_context_falls_back_to_bounded_summary(repository):
    record = repository.save(draft(
        "daily_digest", payload=BriefingPayload(), summary="x" * 2000
    ))
    context = repository.previous_context(
        "daily_digest", draft("daily_digest").scope, before=AS_OF + timedelta(days=1)
    )
    assert isinstance(context, PreviousDailyDigestContext)
    assert context.briefing_id == record.id
    assert context.summary_bullets == ("x" * 160,)
    assert context.active_item_keys == ()


def test_no_previous_briefing(repository):
    assert repository.latest_previous(
        "instrument_note", draft().scope, before=AS_OF
    ) is None
    assert repository.previous_context(
        "daily_digest", draft("daily_digest").scope, before=AS_OF
    ) is None


def test_payload_round_trip_and_unknown_event_time():
    payload = BriefingPayload(items=(item(event_at=None, confidence=None),))
    assert BriefingPayload.model_validate_json(payload.model_dump_json()) == payload
    assert payload.items[0].event_at is None


@pytest.mark.parametrize("changes", [
    {"confidence": "1.01"}, {"confidence": "NaN"}, {"novelty": "invented"},
    {"item_key": ""}, {"event_at": AS_OF.replace(tzinfo=None)}, {"execute": "buy"},
])
def test_item_contract_rejects_invalid_data(changes):
    with pytest.raises(ValidationError):
        item(**changes)


def test_payload_rejects_duplicates_and_unknown_schema_version():
    with pytest.raises(ValidationError):
        BriefingPayload(items=(item(), item()))
    with pytest.raises(ValidationError):
        BriefingPayload(schema_version=2)
    with pytest.raises(ValidationError):
        BriefingPayload(summary_bullets=("x" * 161,))


@pytest.mark.parametrize("changes", [
    {"scope": BriefingScope(scope_type="portfolio")},
    {"instruments": ()},
    {"payload": BriefingPayload(items=(item(instrument_id=2),))},
    {"instruments": (IncludedInstrument(instrument_id=2, included_reason="portfolio"),)},
    {"as_of": AS_OF.replace(tzinfo=None)},
])
def test_draft_rejects_incompatible_scope_or_inclusions(changes):
    with pytest.raises(ValidationError):
        draft(**changes)


def test_save_methods_reject_wrong_type_and_timestamp_lookup_requires_timezone(repository):
    with pytest.raises(ValueError, match="Expected daily_digest"):
        repository.save_daily_digest(draft())
    with pytest.raises(ValueError, match="aware timestamp"):
        repository.latest_previous(
            "instrument_note", draft().scope, before=AS_OF.replace(tzinfo=None)
        )


def test_nightly_pipeline_calls_once_per_instrument_with_explicit_prior(repository):
    prior = repository.save(draft(as_of=AS_OF - timedelta(days=1)))
    inputs = []

    def generate(generation_input):
        inputs.append(generation_input)
        return GeneratedBriefing(
            title="Nightly note", summary="New facts", rendered_markdown="New facts",
            payload=BriefingPayload(items=(item(
                instrument_id=generation_input.instrument_id
            ),)),
            model_name="fake",
        )

    pipeline = BriefingPipeline(repository)
    records = pipeline.process_instruments(
        (IncludedInstrument(instrument_id=2, included_reason="watchlist"),
         *draft().instruments), as_of=AS_OF, generate=generate,
    )
    assert len(records) == len(inputs) == 2
    assert [generation_input.instrument_id for generation_input in inputs] == [1, 2]
    assert [inclusion.included_reason for inclusion in inputs[0].inclusions] == [
        "portfolio", "watchlist",
    ]
    assert inputs[0].previous.briefing_id == prior.id
    assert len(inputs[0].inclusions) == 2
    assert inputs[1].previous is None
    assert records[0].previous_briefing_id == prior.id
    assert records[1].model_name == "fake"


def test_daily_and_weekly_rollups_use_stored_sources_and_latest_item_state(repository):
    old = repository.save(draft(as_of=AS_OF - timedelta(hours=2)))
    latest = repository.save(draft(
        as_of=AS_OF - timedelta(hours=1), status="partial",
        payload=BriefingPayload(items=(
            item("aaa:z"),
            item(novelty="updated"),
            item("aaa:inactive", is_active=False),
            item("aaa:unchanged", novelty="unchanged"),
            item("aaa:a"),
        )),
    ))
    repository.save(draft(status="failed"))
    pipeline = BriefingPipeline(repository)
    daily = pipeline.assemble_daily(start=AS_OF - timedelta(days=1), end=AS_OF)
    payload = BriefingPayload.model_validate(daily.payload)
    assert payload.source_briefing_ids == (latest.id,)
    assert old.id not in payload.source_briefing_ids
    assert [i.item_key for i in payload.items] == [
        "aaa:a", "aaa:earnings", "aaa:z",
    ]
    assert daily.status == "partial"
    weekly = pipeline.assemble_weekly(
        start=AS_OF - timedelta(days=7), end=AS_OF + timedelta(days=1)
    )
    assert weekly.report_type == "weekly_digest"
    assert weekly.status == "partial"
    assert BriefingPayload.model_validate(weekly.payload).source_briefing_ids == (daily.id,)


def test_scope_filter_excludes_watchlist_notes_from_portfolio_rollup(repository):
    repository.save(draft(instrument_id=2, instruments=(
        IncludedInstrument(instrument_id=2, included_reason="watchlist"),
    )))
    included = repository.save(draft())
    digest = BriefingPipeline(repository).assemble_daily(
        start=AS_OF - timedelta(days=1), end=AS_OF + timedelta(hours=1),
        scope_type="portfolio",
    )
    assert digest.scope_type == "portfolio"
    assert BriefingPayload.model_validate(digest.payload).source_briefing_ids == (included.id,)
    assert {i.included_reason for i in repository.inclusions([digest.id])} == {"portfolio"}


def test_empty_rollups_are_partial_and_windows_are_validated(repository):
    pipeline = BriefingPipeline(repository)
    for assemble in (pipeline.assemble_daily, pipeline.assemble_weekly):
        record = assemble(start=AS_OF - timedelta(days=1), end=AS_OF)
        assert record.status == "partial"
        assert BriefingPayload.model_validate(record.payload).items == ()
        assert "No stored briefings" in record.summary
        with pytest.raises(ValueError, match="start must be before end"):
            assemble(start=AS_OF, end=AS_OF)


def test_latest_note_does_not_restore_an_old_portfolio_inclusion(repository):
    repository.save(draft(as_of=AS_OF - timedelta(hours=1)))
    repository.save(draft(instruments=(
        IncludedInstrument(instrument_id=1, included_reason="watchlist"),
    )))
    record = BriefingPipeline(repository).assemble_daily(
        start=AS_OF - timedelta(days=1), end=AS_OF + timedelta(hours=1),
        scope_type="portfolio",
    )
    assert BriefingPayload.model_validate(record.payload).source_briefing_ids == ()
    assert record.status == "partial"


def test_weekly_uses_latest_revision_and_does_not_revive_inactive_items(repository):
    repository.save(draft("daily_digest", as_of=AS_OF - timedelta(days=2)))
    newer = repository.save(draft(
        "daily_digest", as_of=AS_OF - timedelta(days=1),
        payload=BriefingPayload(items=(item(is_active=False),)),
    ))
    revision = repository.save(draft(
        "daily_digest", as_of=AS_OF - timedelta(days=1),
        payload=BriefingPayload(items=(item(is_active=False),)),
    ))
    record = BriefingPipeline(repository).assemble_weekly(
        start=AS_OF - timedelta(days=7), end=AS_OF
    )
    payload = BriefingPayload.model_validate(record.payload)
    assert payload.items == ()
    assert payload.source_briefing_ids[0] == revision.id
    assert newer.id not in payload.source_briefing_ids


def test_lookup_normalizes_offset_and_excludes_same_as_of(repository):
    offset = timezone(timedelta(hours=2))
    record = repository.save(draft(as_of=AS_OF.astimezone(offset)))
    assert repository.latest_previous(
        "instrument_note", draft().scope, before=AS_OF
    ) is None
    assert repository.latest_previous(
        "instrument_note", draft().scope, before=AS_OF + timedelta(seconds=1)
    ).id == record.id


def test_generation_input_rejects_foreign_or_future_context(repository):
    repository.save(draft())
    previous = repository.previous_context(
        "instrument_note", draft().scope, before=AS_OF + timedelta(days=1)
    )
    with pytest.raises(ValidationError):
        InstrumentGenerationInput(
            instrument_id=2, as_of=AS_OF + timedelta(days=1),
            inclusions=(IncludedInstrument(instrument_id=2, included_reason="watchlist"),),
            previous=previous,
        )
    with pytest.raises(ValidationError):
        InstrumentGenerationInput(
            instrument_id=1, as_of=AS_OF, inclusions=draft().instruments,
            previous=previous,
        )


def test_caller_can_roll_back_artifact_and_inclusion_together(repository, db):
    record_id = repository.save(draft()).id
    db.rollback()
    assert db.get(Briefing, record_id) is None
    assert repository.inclusions([record_id]) == []


def test_database_initialization_adds_tables_to_existing_installation(db, monkeypatch):
    import models

    bind = db.get_bind()
    models.BriefingInstrument.__table__.drop(bind)
    models.Briefing.__table__.drop(bind)
    monkeypatch.setattr(models, "engine", bind)
    models.init_db()
    models.init_db()
    record = BriefingRepository(db).save_daily_digest(BriefingDraft(
        report_type="daily_digest", scope=BriefingScope(scope_type="watchlist"),
        as_of=AS_OF, title="Empty", summary="", rendered_markdown="",
        payload=BriefingPayload(),
    ))
    db.commit()
    assert db.get(Briefing, record.id) is not None
