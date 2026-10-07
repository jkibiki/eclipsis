"""Version-one DTOs; authorization, retention and context selection are external."""

from datetime import date, time
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field


Identifier = Annotated[int, Field(gt=0)]
Weight = Annotated[Decimal, Field(ge=0, le=1, allow_inf_nan=False)]
AnalysisMode = Literal["daily_brief", "contextual_qa", "thesis_comparison"]
SectionKey = Literal[
    "yesterday", "today", "portfolio_impact", "thesis_review", "limitations", "answer"
]


class ContractModel(BaseModel):
    """Reject unknown fields; these read-only DTOs are not persistence models."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class Exposure(ContractModel):
    """Deterministic portfolio weight; parent identifies an indirect ETF holding."""

    instrument_id: Identifier
    parent_instrument_id: Identifier | None = None
    weight: Weight | None = None
    as_of: AwareDatetime
    source: str


class PortfolioSnapshot(ContractModel):
    """Read-only exposure snapshot, including incomplete coverage warnings."""

    snapshot_id: Identifier
    as_of: AwareDatetime
    base_currency: str = Field(pattern=r"^[A-Z]{3}$")
    exposures: tuple[Exposure, ...] = ()
    warnings: tuple[str, ...] = ()


class WatchlistSnapshot(ContractModel):
    """Observed instruments, which must not be treated as owned positions."""

    as_of: AwareDatetime
    instrument_ids: tuple[Identifier, ...] = ()


class MarketEvent(ContractModel):
    """Sourced fact or scheduled event; an unknown event time remains absent."""

    event_id: Identifier
    event_type: Literal["earnings", "news", "macro"]
    title: str
    facts: str
    instrument_ids: tuple[Identifier, ...] = ()
    event_date: date
    event_timezone: str
    event_at: AwareDatetime | None = None
    published_at: AwareDatetime | None = None
    fetched_at: AwareDatetime
    source: str
    status: Literal["scheduled", "published", "cancelled"]
    data_status: Literal["current", "stale", "partial"]


class RelevantMarketEvent(ContractModel):
    """Event relevance is calculated outside the LLM, not model confidence."""

    event: MarketEvent
    relevance_score: Weight
    relevance_reason: str


class MemoryScope(ContractModel):
    """Trusted internal scope; explicit None means authorized user-wide memory."""

    user_id: Identifier
    conversation_id: Identifier | None


class ConversationMemorySummary(ContractModel):
    """Bounded interpretation of prior conversation, with explicit expiry."""

    scope: MemoryScope
    summary: str = Field(max_length=2000)
    as_of: AwareDatetime
    expires_at: AwareDatetime
    source_refs: tuple[str, ...] = ()


class ThesisRecord(ContractModel):
    """Versioned working interpretation, never an executable trading instruction."""

    thesis_id: Identifier
    scope: MemoryScope
    statement: str = Field(min_length=1, max_length=2000)
    author: Literal["user", "llm"]
    instrument_ids: tuple[Identifier, ...] = ()
    source_refs: tuple[str, ...] = ()
    created_at: AwareDatetime
    review_after: AwareDatetime
    expires_at: AwareDatetime
    status: Literal["active", "superseded", "withdrawn"] = "active"
    supersedes_id: Identifier | None = None


class ReportSummary(ContractModel):
    """Limited prior narrative, not a new source of market facts."""

    report_id: Identifier
    report_date: date
    data_as_of: AwareDatetime
    summary: str = Field(max_length=2000)


class UserPreferences(ContractModel):
    """Briefing preferences; scheduling and IANA timezone checks are external."""

    language: str = "pl"
    timezone: str = "Europe/Warsaw"
    briefing_local_time: time = time(7, 0)
    briefing_enabled: bool = True
    max_events: int = Field(default=8, ge=1, le=20)
    excluded_topics: tuple[str, ...] = ()
    memory_enabled: bool = True


class AnalystContext(ContractModel):
    """Minimal task-specific data; callers enforce scope, expiry and token budget."""

    mode: AnalysisMode
    as_of: AwareDatetime
    portfolio_snapshot: PortfolioSnapshot | None = None
    watchlist_snapshot: WatchlistSnapshot | None = None
    recent_reports: tuple[ReportSummary, ...] = ()
    relevant_market_events: tuple[RelevantMarketEvent, ...] = ()
    conversation_summary: ConversationMemorySummary | None = None
    stored_theses: tuple[ThesisRecord, ...] = ()
    user_preferences: UserPreferences = Field(default_factory=UserPreferences)
    question: str | None = Field(default=None, min_length=1, max_length=4000)
    warnings: tuple[str, ...] = ()


class BriefInput(ContractModel):
    """Prepared context and local report date; no collection or state mutation."""

    report_date: date
    data_as_of: AwareDatetime
    context: AnalystContext


class BriefSection(ContractModel):
    """Facts and interpretation kept separate, referencing supplied event IDs."""

    key: SectionKey
    facts: str
    interpretation: str = ""
    event_ids: tuple[Identifier, ...] = ()


class ThesisComparison(ContractModel):
    """Non-mutating assessment of a stored thesis against supplied events."""

    thesis_id: Identifier
    event_ids: tuple[Identifier, ...] = ()
    assessment: Literal["supports", "weakens", "unchanged", "insufficient_data"]
    explanation: str


class AnalystResponse(ContractModel):
    """Untrusted narrative; callers must validate sections, references and claims."""

    sections: tuple[BriefSection, ...]
    thesis_comparisons: tuple[ThesisComparison, ...] = ()
    warnings: tuple[str, ...] = ()


class BriefOutput(ContractModel):
    """Generated content only; delivery status belongs to the Telegram adapter."""

    report_date: date
    data_as_of: AwareDatetime
    generated_at: AwareDatetime
    status: Literal["ready", "partial", "fallback"]
    analysis: AnalystResponse
    telegram_messages: tuple[
        Annotated[str, Field(min_length=1, max_length=3500)], ...
    ] = Field(min_length=1, max_length=2)
    warnings: tuple[str, ...] = ()
