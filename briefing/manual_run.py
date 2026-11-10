"""Explicit, small portfolio/watchlist run; never scheduled or retried."""

import re
import uuid
from datetime import datetime, timedelta, timezone
from html import escape

from sqlalchemy import select

from briefing.formatting import format_briefing
from briefing.manual_research import (
    MODEL, PROMPT_VERSION, WEEKLY_PROMPT_VERSION, ManualInstrumentResearch,
)
from briefing.pipeline import BriefingPipeline
from briefing.repository import BriefingRepository, utc_naive
from briefing.storage_schemas import BriefingPayload, BriefingScope, IncludedInstrument
from models import Briefing, GeminiUsageEvent, Instrument, PortfolioLedgerEvent, WatchedInstrument
from schemas import SYMBOL_PATTERN
from services.llm.usage_ledger import GeminiUsageLedger
from services.logging_config import get_logger, request_id
from services.portfolio_ledger import summarize_ledger
from services.time_display import format_warsaw_iso_minute


CATALOG_SYMBOL_ALIASES = {
    "100D.UK": "100D.L",
    "ETFBDIVPL.PL": "ETFBDIVPL.WA",
    "ETFBW20TR.PL": "ETFBW20TR.WA",
    "PKOBP": "PKO.WA",
    "PZU": "PZU.WA",
    "X7PS.DE": "X7PS.MI",
}


def inspect_targets(session, *, selection=None):
    scope = selection.strip().lower() if selection is not None else "portfolio_watchlist"
    symbol = None
    if selection is not None and scope not in {"portfolio", "watchlist"}:
        symbol = selection.strip().upper()
        if len(symbol) > 20 or not re.fullmatch(SYMBOL_PATTERN, symbol):
            raise ValueError("Invalid daily symbol; use e.g. VWCE.DE or EUR/PLN")
    targets = {}
    if scope in {"portfolio", "portfolio_watchlist"} or symbol is not None:
        ledger_positions = summarize_ledger(session.scalars(select(PortfolioLedgerEvent))).positions
        for position in ledger_positions:
            if position.quantity <= 0 or (symbol is not None and position.symbol != symbol):
                continue
            targets.setdefault(position.symbol, []).append("portfolio")
    if scope in {"watchlist", "portfolio_watchlist"} or symbol is not None:
        query = select(WatchedInstrument.symbol).order_by(WatchedInstrument.symbol)
        if symbol is not None:
            query = query.where(WatchedInstrument.symbol == symbol)
        for target_symbol in session.scalars(query):
            targets.setdefault(target_symbol, []).append("watchlist")
    if not targets:
        if symbol is not None:
            if session.scalar(select(Instrument.id).where(Instrument.symbol == symbol)) is None:
                raise ValueError(f"Missing catalog: {symbol}. Register via POST /instruments first")
            raise ValueError(f"{symbol}: add to /portfolio or /watchlist first; catalog-only daily is not supported")
        raise ValueError(f"No instruments selected for {scope}; add entries before running /daily")
    catalog_symbols = {
        candidate
        for symbol in targets
        for candidate in (symbol, CATALOG_SYMBOL_ALIASES.get(symbol, symbol))
    }
    instruments = {row.symbol: row for row in session.scalars(
        select(Instrument).where(Instrument.symbol.in_(catalog_symbols)),
    )}
    result = []
    for symbol, reasons in targets.items():
        instrument = instruments.get(symbol)
        if instrument is None and symbol in CATALOG_SYMBOL_ALIASES:
            instrument = instruments.get(CATALOG_SYMBOL_ALIASES[symbol])
        result.append({
            "symbol": symbol, "reasons": reasons,
            "instrument_id": instrument.id if instrument is not None else None,
        })
    return result


def run_manual_briefing(session_factory, engine_factory, *, as_of, registrations=None,
                        answer_sink=None, selection=None, cadence="daily"):
    utc_naive(as_of)
    if cadence not in {"daily", "weekly"}:
        raise ValueError("cadence must be daily or weekly")
    registrations = registrations or {}
    run_id = "manual-" + uuid.uuid4().hex
    with session_factory() as session:
        targets = inspect_targets(session, selection=selection)
        if set(registrations) - {target["symbol"] for target in targets}:
            raise ValueError("Cannot register instruments outside the selected portfolio/watchlist")
        missing = [target["symbol"] for target in targets if target["instrument_id"] is None]
        if set(missing) - set(registrations):
            raise ValueError(
                "Missing catalog instruments; use POST /instruments or CLI --register-instrument: "
                + ", ".join(symbol for symbol in missing if symbol not in registrations)
            )
        if session.scalar(select(Briefing.id).where(
            Briefing.report_type == "instrument_note", Briefing.as_of == utc_naive(as_of),
        ).limit(1)):
            raise ValueError("Notes already exist at this as_of; refusing another generation")
    store = GeminiUsageLedger.from_env()
    budget_before = store.snapshot()
    if budget_before["remaining"] < len(targets) * budget_before["reservation"]:
        raise ValueError("Insufficient Search budget for the entire manual test")
    engine = engine_factory()
    with session_factory() as session:
        for target in targets:
            if target["instrument_id"] is None:
                asset_type, currency = registrations[target["symbol"]]
                if asset_type not in {"STOCK", "ETF"} or currency not in {"PLN", "EUR", "USD"}:
                    raise ValueError("Unsupported explicit catalog metadata")
                instrument = Instrument(symbol=target["symbol"], name=target["symbol"],
                                        asset_type=asset_type, currency=currency,
                                        data_source="manual_briefing_registration")
                session.add(instrument)
                session.flush()
                target["instrument_id"] = instrument.id
        session.commit()
    with session_factory() as session:
        instruments = {row.id: row for row in session.scalars(select(Instrument).where(
            Instrument.id.in_([target["instrument_id"] for target in targets]),
        ))}
        research = ManualInstrumentResearch(
            engine, instruments, answer_sink=answer_sink, cadence=cadence,
        )
        repository = BriefingRepository(session)
        pipeline = BriefingPipeline(repository)
        token = request_id.set(run_id)
        component_logger = get_logger("web_search")
        was_disabled = component_logger.disabled
        component_logger.disabled = True
        notes = []
        try:
            for target in targets:
                inclusions = tuple(IncludedInstrument(
                    instrument_id=target["instrument_id"], included_reason=reason,
                ) for reason in target["reasons"])
                note = pipeline.process_instruments(
                    inclusions, as_of=as_of, generate=research.generate,
                )[0]
                session.commit()
                notes.append(note)
        finally:
            component_logger.disabled = was_disabled
            request_id.reset(token)
        scope_type = selection.strip().lower() if selection is not None else "portfolio_watchlist"
        if scope_type not in {"portfolio", "watchlist"}:
            scope_type = "portfolio_watchlist"
        digest = pipeline.assemble_daily(
            start=as_of, end=as_of + timedelta(microseconds=1), scope_type=scope_type,
        )
        if set(digest.payload["source_briefing_ids"]) != {note.id for note in notes}:
            raise ValueError("Manual digest must contain exactly this run's notes")
        digest_scope = selection.strip() if selection is not None else "portfolio i watchlista"
        if cadence == "weekly":
            previous = repository.latest_previous(
                "weekly_digest", BriefingScope(scope_type=scope_type),
                before=as_of + timedelta(microseconds=1),
            )
            digest.report_type = "weekly_digest"
            digest.previous_briefing_id = previous.id if previous else None
            digest.title = f"Reczny raport tygodniowy: {digest_scope}"
            digest.prompt_template_version = "manual-weekly-digest-v1-per-instrument"
            digest_heading = "# Reczny raport tygodniowy"
        else:
            digest.title = f"Reczny briefing testowy: {digest_scope}"
            digest.prompt_template_version = "manual-digest-v2-per-instrument"
            digest_heading = "# Reczny briefing TESTOWY"
        digest.model_name = MODEL
        digest.payload = {**digest.payload, "source_briefing_ids": [note.id for note in notes]}
        digest.rendered_markdown = "\n\n".join([
            "\n".join([
                digest_heading,
                f"Dane do: {format_warsaw_iso_minute(as_of)}",
            ]),
            "Bez wag portfela, pelnego skladu ETF i niezaleznej weryfikacji faktow.",
            *(note.rendered_markdown for note in notes),
        ])
        session.commit()
        digest_id = digest.id
        note_ids = [note.id for note in notes]
        preview = digest.rendered_markdown
    with session_factory() as session:
        current_targets = inspect_targets(session, selection=selection)
        if [(row["symbol"], row["reasons"]) for row in current_targets] != [
            (row["symbol"], row["reasons"]) for row in targets
        ]:
            raise ValueError("Portfolio/watchlist membership changed during the run; review stored notes")
        events = session.scalars(select(GeminiUsageEvent).where(
            GeminiUsageEvent.request_id == run_id,
        ).order_by(GeminiUsageEvent.started_at)).all()
        usage = [{field: getattr(event, field) for field in (
            "id", "purpose", "http_sent", "model", "model_version", "status",
            "http_status", "latency_ms",
            "input_tokens", "output_tokens", "thinking_tokens", "total_tokens",
            "search_queries", "search_units",
        )} for event in events]
    return {
        "run_id": run_id, "as_of": as_of.isoformat(), "targets": targets,
        "note_ids": note_ids, "digest_id": digest_id,
        "daily_digest_id": digest_id if cadence == "daily" else None,
        "cadence": cadence, "status": "partial",
        "usage": usage, "budget_before": budget_before, "budget_after": store.snapshot(),
        "preview": preview,
    }


def deliver_manual_digest(session_factory, digest_id, send_message):
    from services.telegram_formatting import format_ask_messages

    with session_factory() as session:
        digest = session.get(Briefing, digest_id)
        if digest is None or digest.status == "failed":
            raise ValueError("Not a successful manual digest")
        expected_digest_versions = {
            "daily_digest": (
                "manual-digest-v2-per-instrument", PROMPT_VERSION,
            ),
            "weekly_digest": (
                "manual-weekly-digest-v1-per-instrument", WEEKLY_PROMPT_VERSION,
            ),
        }
        expected_versions = expected_digest_versions.get(digest.report_type)
        if expected_versions is None or digest.prompt_template_version != expected_versions[0]:
            raise ValueError("Not a supported manual digest")
        if digest.delivery_status is not None:
            raise ValueError("Delivery already attempted; inspect before any explicit resend")
        source_ids = BriefingPayload.model_validate(digest.payload).source_briefing_ids
        notes = [session.get(Briefing, note_id) for note_id in source_ids]
        if not notes or any(
            note is None or note.report_type != "instrument_note" or note.status == "failed"
            or note.prompt_template_version != expected_versions[1]
            or note.as_of + timedelta(microseconds=1) != digest.as_of
            for note in notes
        ):
            raise ValueError("Digest requires this run's valid instrument notes")
        if any(note.delivery_status is not None for note in notes):
            raise ValueError("Instrument delivery already attempted; inspect before any explicit resend")
        digest.delivery_channel, digest.delivery_status = "telegram", "sending"
        session.commit()
        message_count = 0
        for note in notes:
            continuation = f"<b>{escape(note.title)}</b>\n"
            continuation_length = len(continuation.encode("utf-16-le")) // 2
            messages = format_ask_messages(
                format_briefing(note.rendered_markdown), limit=min(3500, 3900 - continuation_length),
            )
            note.delivery_channel, note.delivery_status = "telegram", "sending"
            session.commit()
            try:
                for index, message in enumerate(messages):
                    send_message((continuation if index else "") + message)
                    message_count += 1
            except Exception:
                note.delivery_status = "unknown"
                digest.delivery_status = "unknown"
                session.commit()
                raise
            note.delivery_status = "sent"
            note.sent_at = datetime.now(timezone.utc).replace(tzinfo=None)
            session.commit()
        digest.delivery_status = "sent"
        digest.sent_at = datetime.now(timezone.utc).replace(tzinfo=None)
        session.commit()
        return message_count