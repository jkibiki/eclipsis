"""Append-only artifact storage; callers own commit/rollback and authorization."""

from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from briefing.storage_schemas import (
    BriefingDraft,
    BriefingPayload,
    BriefingScope,
    PreviousBriefingContext,
    PreviousDailyDigestContext,
    PreviousInstrumentBriefingContext,
    ReportType,
)
from models import Briefing, BriefingInstrument


def utc_naive(value: datetime) -> datetime:
    """Follow the database's UTC convention without silently accepting local time."""
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("An aware timestamp is required")
    return value.astimezone(timezone.utc).replace(tzinfo=None)


class BriefingRepository:
    def __init__(self, session: Session):
        self.session = session

    def latest_previous(
        self, report_type: ReportType, scope: BriefingScope, *, before: datetime
    ) -> Briefing | None:
        """Failed attempts and same/future as_of records are not prior context."""
        return self.session.scalars(
            select(Briefing).where(
                Briefing.report_type == report_type,
                Briefing.scope_type == scope.scope_type,
                Briefing.instrument_id == scope.instrument_id,
                Briefing.as_of < utc_naive(before),
                Briefing.status.in_(("ready", "partial")),
            ).order_by(
                Briefing.as_of.desc(), Briefing.generated_at.desc(), Briefing.id.desc()
            ).limit(1)
        ).first()

    def save(self, draft: BriefingDraft) -> Briefing:
        previous = self.latest_previous(
            draft.report_type, draft.scope, before=draft.as_of
        )
        record = Briefing(
            report_type=draft.report_type,
            scope_type=draft.scope.scope_type,
            instrument_id=draft.scope.instrument_id,
            as_of=utc_naive(draft.as_of),
            generated_at=utc_naive(draft.generated_at),
            status=draft.status,
            title=draft.title,
            summary=draft.summary,
            rendered_markdown=draft.rendered_markdown,
            payload=draft.payload.model_dump(mode="json"),
            previous_briefing_id=previous.id if previous else None,
            model_name=draft.model_name,
            prompt_template_version=draft.prompt_template_version,
            delivery_channel=draft.delivery_channel,
            delivery_status=draft.delivery_status,
            sent_at=utc_naive(draft.sent_at) if draft.sent_at else None,
        )
        self.session.add(record)
        self.session.flush()
        self.session.add_all(
            BriefingInstrument(briefing_id=record.id, **item.model_dump())
            for item in draft.instruments
        )
        self.session.flush()
        return record

    def save_instrument_note(self, draft: BriefingDraft) -> Briefing:
        return self._save_type(draft, "instrument_note")

    def save_daily_digest(self, draft: BriefingDraft) -> Briefing:
        return self._save_type(draft, "daily_digest")

    def save_weekly_digest(self, draft: BriefingDraft) -> Briefing:
        return self._save_type(draft, "weekly_digest")

    def _save_type(self, draft: BriefingDraft, report_type: ReportType) -> Briefing:
        if draft.report_type != report_type:
            raise ValueError(f"Expected {report_type}")
        return self.save(draft)

    def previous_context(
        self, report_type: ReportType, scope: BriefingScope, *, before: datetime
    ) -> PreviousBriefingContext | None:
        record = self.latest_previous(report_type, scope, before=before)
        if record is None:
            return None
        payload = BriefingPayload.model_validate(record.payload)
        context_type = {
            "instrument_note": PreviousInstrumentBriefingContext,
            "daily_digest": PreviousDailyDigestContext,
        }.get(report_type, PreviousBriefingContext)
        return context_type(
            briefing_id=record.id,
            report_type=report_type,
            scope=scope,
            as_of=record.as_of.replace(tzinfo=timezone.utc),
            generated_at=record.generated_at.replace(tzinfo=timezone.utc),
            summary_bullets=payload.summary_bullets or (
                (record.summary[:160],) if record.summary else ()
            ),
            active_item_keys=tuple(dict.fromkeys(
                item.item_key for item in payload.items if item.is_active
            ))[:10],
        )

    def list_artifacts(
        self, report_type: ReportType, *, start: datetime, end: datetime,
        scope: BriefingScope | None = None,
    ) -> list[Briefing]:
        """Successful sources in [start, end), newest first, including revisions."""
        start_utc, end_utc = utc_naive(start), utc_naive(end)
        if start_utc >= end_utc:
            raise ValueError("start must be before end")
        query = select(Briefing).where(
            Briefing.report_type == report_type,
            Briefing.status.in_(("ready", "partial")),
            Briefing.as_of >= start_utc,
            Briefing.as_of < end_utc,
        )
        if scope is not None:
            query = query.where(
                Briefing.scope_type == scope.scope_type,
                Briefing.instrument_id == scope.instrument_id,
            )
        return list(self.session.scalars(query.order_by(
            Briefing.as_of.desc(), Briefing.generated_at.desc(), Briefing.id.desc()
        )))

    def inclusions(self, briefing_ids: list[int]) -> list[BriefingInstrument]:
        return list(self.session.scalars(
            select(BriefingInstrument).where(
                BriefingInstrument.briefing_id.in_(briefing_ids)
            ).order_by(BriefingInstrument.id)
        ))
