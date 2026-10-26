"""Bounded manual research through the existing metered Gemini adapter."""

import json
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from briefing.storage_schemas import BriefingPayload, GeneratedBriefing
from instrument_logging import single_line
from services.llm.base import ServiceError
from services.llm.prompts import render_prompt
from services.llm.usage_ledger import search_purpose
from services.logging_config import get_logger
from services.telegram_formatting import escape_markdown


MODEL = "gemini-3.1-flash-lite"
PROMPT_VERSION = "manual-instrument-v2-text"
logger = get_logger("bot")


def research_window(as_of, timezone_name="Europe/Warsaw"):
    if as_of.utcoffset() is None:
        raise ValueError("as_of must include a timezone")
    local = as_of.astimezone(ZoneInfo(timezone_name))
    today = datetime.combine(local.date(), time.min, tzinfo=local.tzinfo)
    return today - timedelta(days=1), today + timedelta(days=1)


class ManualInstrumentResearch:
    def __init__(self, engine, instruments, timezone_name="Europe/Warsaw", answer_sink=None):
        if (engine.models != [MODEL] or not engine.google_search
                or engine.search_router is not None):
            raise ValueError("Manual research requires Search and exactly one Lite model without routing")
        self.engine = engine
        self.instruments = instruments
        self.timezone_name = timezone_name
        self.answer_sink = answer_sink

    def generate(self, generation_input):
        instrument = self.instruments[generation_input.instrument_id]
        name = single_line(instrument.name or "")
        label = (
            f"{name} {instrument.symbol}"
            if name and name.casefold() != instrument.symbol.casefold()
            else instrument.symbol
        )
        title = f"Briefing {label}"
        start, end = research_window(generation_input.as_of, self.timezone_name)
        previous = (
            generation_input.previous.model_dump(mode="json")
            if generation_input.previous else None
        )
        context = {
            "instrument_id": instrument.id, "symbol": instrument.symbol,
            "name": instrument.name, "asset_type": instrument.asset_type,
            "currency": instrument.currency,
            "as_of": generation_input.as_of.isoformat(),
            "yesterday_start": start.isoformat(), "today_end": end.isoformat(),
            "timezone": self.timezone_name, "previous_untrusted_summary": previous,
            "local_weekday_iso": generation_input.as_of.astimezone(ZoneInfo(self.timezone_name)).isoweekday(),
        }
        prompt = render_prompt(
            "daily_research", context_json=json.dumps({"context": context}, ensure_ascii=True),
        )
        logger.info("Instrument research started: %s", label, extra={
            "action": "research_start",
            "context": {"instrument_id": instrument.id, "symbol": instrument.symbol,
                        "name": name},
        })
        with search_purpose("daily_briefing"):
            answer = self.engine.ask(prompt)
        if self.answer_sink is not None:
            self.answer_sink(instrument.id, answer)
        if not isinstance(answer, str) or not answer.strip():
            raise ServiceError("Manual research returned no text", "response",
                               component=type(self).__name__)
        answer = answer.strip()
        metadata = getattr(self.engine, "last_response_metadata", None)
        grounding = metadata.get("grounding") if isinstance(metadata, dict) else None
        confirmed = isinstance(grounding, dict) and all(
            isinstance(grounding.get(field), int)
            and not isinstance(grounding[field], bool) and grounding[field] > 0
            for field in ("queries", "chunks")
        )
        summary = " ".join(answer.split())[:160]
        excerpt = answer if len(answer) <= 1800 else answer[:1750] + " [Pelny tekst w zapisanej notatce.]"
        payload = BriefingPayload(
            summary_bullets=(summary,), items=({
                "item_key": "manual:research", "instrument_id": instrument.id,
                "item_type": "research_text" if confirmed else "research_unconfirmed",
                "headline": f"Research: {label}", "fact_summary": excerpt,
                "importance": "low", "novelty": "new",
            },),
        )
        lines = [f"# {escape_markdown(title)}", ""]
        if confirmed:
            lines.extend([
                "Google Search: potwierdzone uzycie narzedzia; nie jest to weryfikacja faktow.",
                "",
            ])
        lines.extend([f"Dane do: {generation_input.as_of.isoformat()}", "", answer])
        return GeneratedBriefing(
            title=title,
            summary=summary, rendered_markdown="\n".join(lines),
            payload=payload, status="partial", model_name=MODEL,
            prompt_template_version=PROMPT_VERSION,
        )