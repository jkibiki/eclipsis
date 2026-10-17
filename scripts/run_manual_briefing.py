"""Preview or explicitly execute one small manual briefing, never a schedule."""

import argparse
import json
import os
from datetime import datetime, timezone
from pathlib import Path

from briefing.manual_research import MODEL
from briefing.manual_run import deliver_manual_digest, inspect_targets, run_manual_briefing
from models import Briefing, BriefingInstrument, SessionLocal, engine
from services.llm.gemini_api_service import GeminiAPIWebSearchEngine


def registration(value):
    parts = value.split(":")
    if len(parts) != 3 or not all(parts):
        raise argparse.ArgumentTypeError("Expected SYMBOL:STOCK|ETF:PLN|EUR|USD")
    return parts[0], (parts[1], parts[2])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--send-telegram", action="store_true")
    parser.add_argument("--register-instrument", type=registration, action="append", default=[])
    parser.add_argument("--as-of", type=datetime.fromisoformat)
    arguments = parser.parse_args()
    as_of = arguments.as_of or datetime.now(timezone.utc)
    if as_of.utcoffset() is None or as_of > datetime.now(timezone.utc):
        parser.error("--as-of must include a timezone and cannot be in the future")
    if arguments.send_telegram and not arguments.execute:
        parser.error("--send-telegram requires --execute")
    with SessionLocal() as session:
        plan = inspect_targets(session)
    if not arguments.execute:
        print(json.dumps({"execute": False, "model": MODEL, "max_calls": len(plan),
                          "as_of": as_of.isoformat(), "targets": plan}, indent=2))
        return
    from telegram_bot import Settings, TelegramClient

    settings = Settings.from_env() if arguments.send_telegram else None
    Briefing.__table__.create(engine, checkfirst=True)
    BriefingInstrument.__table__.create(engine, checkfirst=True)

    def create_engine():
        adapter = GeminiAPIWebSearchEngine(models=[MODEL], timeout=90)
        if adapter.search_router is not None or not adapter.google_search:
            parser.error("Explicit Google Search opt-in and disabled strict router are required")
        return adapter

    directory = Path.home() / ".local/state/eclipsis/manual-briefing" / as_of.strftime("%Y%m%dT%H%M%S%fZ")
    directory.mkdir(mode=0o700, parents=True, exist_ok=False)

    def save_private(name, value):
        with os.fdopen(os.open(directory / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
                       "w", encoding="utf-8") as output:
            json.dump(value, output, ensure_ascii=True, indent=2, default=str)

    result = run_manual_briefing(
        SessionLocal, create_engine, as_of=as_of,
        registrations=dict(arguments.register_instrument),
        answer_sink=lambda instrument_id, answer: save_private(
            f"instrument-{instrument_id}.json", {"instrument_id": instrument_id, "answer": answer},
        ),
    )
    result["private_artifact_directory"] = str(directory)
    save_private("result.json", result)
    print(json.dumps(result, ensure_ascii=True, indent=2, default=str), flush=True)
    if settings is not None:
        telegram = TelegramClient(settings.token)
        try:
            count = deliver_manual_digest(
                SessionLocal, result["daily_digest_id"],
                lambda message: telegram.send_message(settings.allowed_user_id, message, parse_mode="HTML"),
            )
        finally:
            telegram.client.close()
        print(json.dumps({"delivery": "sent", "telegram_parts": count}))
        save_private("delivery.json", {"status": "sent", "telegram_parts": count})


if __name__ == "__main__":
    main()