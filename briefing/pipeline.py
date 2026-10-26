"""Provider-neutral nightly entry point and intentionally basic stored rollups."""

from collections.abc import Callable, Iterable
from datetime import datetime

from briefing.repository import BriefingRepository
from briefing.storage_schemas import (
    BriefingDraft,
    BriefingPayload,
    BriefingScope,
    DigestScope,
    GeneratedBriefing,
    IncludedInstrument,
    InstrumentGenerationInput,
)
from models import Briefing
from services.telegram_formatting import escape_markdown


class BriefingPipeline:
    """No scheduling, network calls or delivery; caller controls transactions."""

    def __init__(self, repository: BriefingRepository):
        self.repository = repository

    def process_instruments(
        self, inclusions: Iterable[IncludedInstrument], *, as_of: datetime,
        generate: Callable[[InstrumentGenerationInput], GeneratedBriefing],
    ) -> list[Briefing]:
        """Invoke a future research adapter serially, once per instrument.

        Adapters receive explicit prior context and must fetch/validate their own
        facts. They have no portfolio mutation tools. Exceptions propagate so the
        caller can roll back or retry with an explicit policy.
        """
        grouped = {}
        for inclusion in inclusions:
            grouped.setdefault(inclusion.instrument_id, {})[
                inclusion.included_reason
            ] = inclusion
        records = []
        for instrument_id, reasons in sorted(grouped.items()):
            scope = BriefingScope(scope_type="instrument", instrument_id=instrument_id)
            previous = self.repository.previous_context(
                "instrument_note", scope, before=as_of
            )
            generation_input = InstrumentGenerationInput(
                instrument_id=instrument_id, as_of=as_of,
                inclusions=tuple(reasons[reason] for reason in sorted(reasons)),
                previous=previous,
            )
            content = generate(generation_input)
            records.append(self.repository.save_instrument_note(BriefingDraft(
                **content.model_dump(),
                report_type="instrument_note", scope=scope, as_of=as_of,
                instruments=generation_input.inclusions,
            )))
        return records

    def assemble_daily(
        self, *, start: datetime, end: datetime,
        scope_type: DigestScope = "portfolio_watchlist",
    ) -> Briefing:
        """Compose latest notes per instrument in the explicit reporting window."""
        return self._assemble(
            start=start, end=end, scope_type=scope_type, weekly=False
        )

    def assemble_weekly(
        self, *, start: datetime, end: datetime,
        scope_type: DigestScope = "portfolio_watchlist",
    ) -> Briefing:
        """Roll up stored daily digests, treating equal as_of as revisions.

        Callers must reuse stable daily window endpoints on retry; this layer
        does not infer local calendar days or normalize timestamps to midnight.
        """
        return self._assemble(
            start=start, end=end, scope_type=scope_type, weekly=True
        )

    def _assemble(
        self, *, start: datetime, end: datetime, scope_type: DigestScope, weekly: bool
    ) -> Briefing:
        scope = BriefingScope(scope_type=scope_type)
        candidates = self.repository.list_artifacts(
            "daily_digest" if weekly else "instrument_note",
            start=start, end=end, scope=scope if weekly else None,
        )
        all_inclusions = self.repository.inclusions([r.id for r in candidates])
        by_briefing = {}
        for inclusion in all_inclusions:
            if scope_type == "portfolio_watchlist" or inclusion.included_reason == scope_type:
                by_briefing.setdefault(inclusion.briefing_id, []).append(inclusion)
        sources, seen = [], set()
        for record in candidates:
            key = record.as_of if weekly else record.instrument_id
            if key in seen:
                continue
            seen.add(key)
            if not weekly and record.id not in by_briefing:
                continue
            sources.append(record)

        inclusions, items, bullets = {}, {}, []
        for record in sources:
            for inclusion in by_briefing.get(record.id, ()):
                key = (inclusion.instrument_id, inclusion.included_reason)
                inclusions.setdefault(key, IncludedInstrument(
                    instrument_id=inclusion.instrument_id,
                    included_reason=inclusion.included_reason,
                    position_weight=inclusion.position_weight,
                ))
            payload = BriefingPayload.model_validate(record.payload)
            bullets.extend(payload.summary_bullets or (
                (record.summary[:160],) if record.summary else ()
            ))
            allowed_ids = {i.instrument_id for i in by_briefing.get(record.id, ())}
            for item in payload.items:
                if item.instrument_id is None or item.instrument_id in allowed_ids:
                    items.setdefault((item.instrument_id, item.item_key), item)

        selected = [
            item for item in items.values()
            if item.is_active and (weekly or item.novelty != "unchanged")
        ]
        selected.sort(key=lambda item: (
            {"high": 0, "medium": 1, "low": 2}[item.importance],
            item.instrument_id or 0,
            item.item_key,
        ))
        payload = BriefingPayload(
            summary_bullets=tuple(dict.fromkeys(bullets))[:5],
            items=tuple(selected[:12 if weekly else 6]),
            source_briefing_ids=tuple(record.id for record in sources),
        )
        title = "Weekly digest" if weekly else "Daily digest"
        summary = "\n".join(payload.summary_bullets)
        if not sources:
            summary = "No stored briefings available for this reporting window."
        markdown = f"# {title}\n\n{summary}"
        if payload.items:
            markdown += "\n\n" + "\n".join(
                f"- {escape_markdown(item.headline)}: {item.fact_summary}" for item in payload.items
            )
        draft = BriefingDraft(
            report_type="weekly_digest" if weekly else "daily_digest",
            scope=scope, as_of=end, title=title, summary=summary,
            rendered_markdown=markdown, payload=payload,
            instruments=tuple(inclusions.values()),
            status="partial" if not sources or any(
                r.status == "partial" for r in sources
            ) else "ready",
        )
        return self.repository.save(draft)
