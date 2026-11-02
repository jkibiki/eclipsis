"""Suggest exact read-only aliases from routing history; never activate them."""

import argparse
import json
import math
import re
from collections import defaultdict

from logging_config import redact
from telegram_bot import _normalize_alias_text, _read_only_alias


METHOD_COMMANDS = {
    "quota.get": "/quota", "fx.impact": "/fx",
    "currency.exposure": "/exposure", "portfolio.results": "/results",
    "portfolio.list": "/portfolio", "watchlist.list": "/watchlist",
}


def suggest_aliases(events, min_occurrences=2):
    if min_occurrences < 2:
        raise ValueError("At least two independent requests are required")
    decisions = defaultdict(lambda: defaultdict(set))
    for event in events:
        query = event.get("query")
        identifier = event.get("request_id")
        confidence = event.get("confidence")
        command = METHOD_COMMANDS.get(event.get("method"))
        if (event.get("outcome") != "decided" or event.get("engine") == "alias"
                or not isinstance(query, str) or not query or len(query) > 160
                or not isinstance(identifier, str) or not identifier
                or not isinstance(confidence, (int, float)) or not math.isfinite(confidence)
                or confidence < 0.95 or event.get("query_truncated")
                or redact(query) != query or "***" in query):
            continue
        normalized = _normalize_alias_text(query)
        if (normalized.startswith("/") or _read_only_alias(query)
                or re.search(r"\b(nie|dodaj|usun|kup|sprzedaj|zmien|zapisz|oraz|i)\b", normalized)):
            continue
        decisions[normalized][command].add(identifier)
    return {
        phrase: next(iter(commands))
        for phrase, commands in sorted(decisions.items())
        if len(commands) == 1 and None not in commands
        and len(next(iter(commands.values()))) >= min_occurrences
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--min-occurrences", type=int, default=2)
    options = parser.parse_args()
    from sqlalchemy import select
    from models import Log, SessionLocal

    events = []
    with SessionLocal() as db:
        messages = db.scalars(select(Log.message).where(
            Log.user_action == "telegram.nl_routing",
        ).order_by(Log.id.desc()).limit(10000))
        for message in messages:
            try:
                event = json.loads(message)
            except (TypeError, ValueError):
                continue
            if isinstance(event, dict):
                events.append(event)
    print("# Proposals only: review before adding to config/aliases.toml")
    print("[aliases]")
    for phrase, command in suggest_aliases(events, options.min_occurrences).items():
        print(f"{json.dumps(phrase, ensure_ascii=False)} = {json.dumps(command)}")


if __name__ == "__main__":
    main()
