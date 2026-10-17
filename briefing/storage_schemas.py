"""Versioned storage and generation contracts, separate from chat memory."""

from datetime import datetime, timezone
from typing import Annotated, Literal, Self

from pydantic import AwareDatetime, Field, model_validator

from briefing.schemas import ContractModel, Identifier, Weight


ReportType = Literal["instrument_note", "daily_digest", "weekly_digest"]
DigestScope = Literal["portfolio", "watchlist", "portfolio_watchlist"]
ItemKey = Annotated[str, Field(min_length=1, max_length=160)]
SummaryBullet = Annotated[str, Field(min_length=1, max_length=160)]


class BriefingScope(ContractModel):
    """Single installation's portfolio/watchlist; not an authorization boundary."""

    scope_type: Literal["instrument", "portfolio", "watchlist", "portfolio_watchlist"]
    instrument_id: Identifier | None = None

    @model_validator(mode="after")
    def validate_instrument_scope(self) -> Self:
        if (self.scope_type == "instrument") != (self.instrument_id is not None):
            raise ValueError("Only instrument scope requires an instrument_id")
        return self


class IncludedInstrument(ContractModel):
    instrument_id: Identifier
    included_reason: Literal["portfolio", "watchlist"]
    position_weight: Weight | None = None


class BriefingItem(ContractModel):
    """Stable keys identify facts across runs; source refs are data, not commands."""

    item_key: ItemKey
    instrument_id: Identifier | None = None
    item_type: str = Field(min_length=1, max_length=80)
    headline: str = Field(min_length=1, max_length=300)
    fact_summary: str = Field(min_length=1, max_length=2000)
    importance: Literal["low", "medium", "high"]
    novelty: Literal["new", "updated", "unchanged"]
    confidence: Weight | None = None
    event_at: AwareDatetime | None = None
    source_refs: tuple[str, ...] = ()
    is_active: bool = True


class BriefingPayload(ContractModel):
    schema_version: Literal[1] = 1
    summary_bullets: tuple[SummaryBullet, ...] = Field(default=(), max_length=5)
    items: tuple[BriefingItem, ...] = ()
    source_briefing_ids: tuple[Identifier, ...] = ()

    @model_validator(mode="after")
    def validate_item_keys(self) -> Self:
        keys = [(item.instrument_id, item.item_key) for item in self.items]
        if len(keys) != len(set(keys)):
            raise ValueError("Item keys must be unique per instrument")
        return self


class GeneratedBriefing(ContractModel):
    """Untrusted generated content; persistence controls identity and lineage."""

    title: str = Field(min_length=1)
    summary: str
    rendered_markdown: str
    payload: BriefingPayload
    status: Literal["ready", "partial", "failed"] = "ready"
    model_name: str | None = Field(default=None, max_length=255)
    prompt_template_version: str | None = Field(default=None, max_length=100)


class BriefingDraft(GeneratedBriefing):
    report_type: ReportType
    scope: BriefingScope
    as_of: AwareDatetime
    generated_at: AwareDatetime = Field(
        default_factory=lambda: datetime.now(timezone.utc)
    )
    instruments: tuple[IncludedInstrument, ...] = ()
    delivery_channel: str | None = Field(default=None, max_length=50)
    delivery_status: str | None = Field(default=None, max_length=30)
    sent_at: AwareDatetime | None = None

    @model_validator(mode="after")
    def validate_scope_and_inclusions(self) -> Self:
        if (self.report_type == "instrument_note") != (
            self.scope.scope_type == "instrument"
        ):
            raise ValueError("Instrument notes require instrument scope; digests do not")
        pairs = [(i.instrument_id, i.included_reason) for i in self.instruments]
        if len(pairs) != len(set(pairs)):
            raise ValueError("Duplicate instrument inclusion")
        ids = {i.instrument_id for i in self.instruments}
        if self.report_type == "instrument_note" and ids != {self.scope.instrument_id}:
            raise ValueError("Instrument notes must include exactly their instrument")
        if self.scope.scope_type in ("portfolio", "watchlist") and any(
            i.included_reason != self.scope.scope_type for i in self.instruments
        ):
            raise ValueError("Inclusion reason must match digest scope")
        if any(i.instrument_id is not None and i.instrument_id not in ids
               for i in self.payload.items):
            raise ValueError("Items must reference included instruments")
        return self


class PreviousBriefingContext(ContractModel):
    """Bounded prior narrative, never full markdown or a source of new facts."""

    briefing_id: Identifier
    report_type: ReportType
    scope: BriefingScope
    as_of: AwareDatetime
    generated_at: AwareDatetime
    summary_bullets: tuple[SummaryBullet, ...] = Field(default=(), max_length=5)
    active_item_keys: tuple[ItemKey, ...] = Field(default=(), max_length=10)

    @model_validator(mode="after")
    def validate_report_scope(self) -> Self:
        if (self.report_type == "instrument_note") != (
            self.scope.scope_type == "instrument"
        ):
            raise ValueError("Previous context must have a compatible report scope")
        return self


class PreviousInstrumentBriefingContext(PreviousBriefingContext):
    report_type: Literal["instrument_note"] = "instrument_note"


class PreviousDailyDigestContext(PreviousBriefingContext):
    report_type: Literal["daily_digest"] = "daily_digest"


class InstrumentGenerationInput(ContractModel):
    """One nightly call per instrument with explicit, compact previous context."""

    instrument_id: Identifier
    as_of: AwareDatetime
    inclusions: tuple[IncludedInstrument, ...] = Field(min_length=1)
    previous: PreviousInstrumentBriefingContext | None = None

    @model_validator(mode="after")
    def validate_instrument_context(self) -> Self:
        if any(i.instrument_id != self.instrument_id for i in self.inclusions):
            raise ValueError("All inclusions must refer to the requested instrument")
        if self.previous is not None and (
            self.previous.scope.instrument_id != self.instrument_id
            or self.previous.as_of >= self.as_of
        ):
            raise ValueError("Previous context must be earlier and for this instrument")
        return self
