"""Send a fictional formatting sample using the existing bot, without app services."""

import html
import http.client
import json
import os
import re
import sys
import urllib.error
import urllib.request

from scripts.preview_payloads import load_payload
from services.telegram_currency_formatting import (
    _currency_report_html_chunks, _currency_report_plain_chunks, _format_currency_report,
)
from services.telegram_formatting import _length, format_ask_messages


def required_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise ValueError(f"Missing required environment variable: {name}")
    return value


def send_preview() -> None:
    kind = os.environ.get("PREVIEW_KIND", "ask")
    scenario = os.environ.get("PREVIEW_SCENARIO", "happy")
    sample = load_payload(kind, scenario)
    token = required_env("TELEGRAM_BOT_TOKEN")
    chat_id = required_env("TELEGRAM_ALLOWED_USER_ID")
    if not re.fullmatch(r"[1-9][0-9]*", chat_id):
        raise ValueError(
            "TELEGRAM_ALLOWED_USER_ID must be a positive numeric user ID, not a group/chat name."
        )
    branch = required_env("GITHUB_REF_NAME")
    sha = required_env("GITHUB_SHA")
    actor = os.environ.get("GITHUB_TRIGGERING_ACTOR", "").strip() or required_env("GITHUB_ACTOR")
    parse_mode = None if kind == "exposure" else "HTML"

    def metadata(value: str) -> str:
        value = value.replace("\r", " ").replace("\n", " ")
        return f"<code>{html.escape(value)}</code>" if parse_mode else value

    header = (
        "🧪 PREVIEW — TEST\n"
        f"Branch: {metadata(branch)}\n"
        f"Commit: {metadata(sha[:7])}\n"
        f"Actor: {metadata(actor)}\n"
        f"Method: {metadata(kind)} / {metadata(scenario)}\n\n"
    )
    limit = 3900 - _length(header)
    if limit < 100:
        raise ValueError("Preview metadata is too long.")
    if kind == "ask":
        chunks = format_ask_messages(sample, limit=limit)
    else:
        report = _format_currency_report(sample, kind)
        chunker = _currency_report_html_chunks if kind == "fx" else _currency_report_plain_chunks
        chunks = chunker(report, limit=limit)
    for chunk in chunks:
        send_message(token, chat_id, header + chunk, parse_mode)


def send_message(token: str, chat_id: str, text: str, parse_mode: str | None) -> None:
    if _length(text) > 4096:
        raise ValueError("Preview message exceeds the Telegram limit.")
    payload = {
        "chat_id": chat_id,
        "text": text,
        "disable_notification": True,
        "disable_web_page_preview": True,
    }
    if parse_mode:
        payload["parse_mode"] = parse_mode
    request = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/sendMessage",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            result = json.load(response)
    except urllib.error.HTTPError as error:
        raise ValueError(
            f"Telegram API returned HTTP {error.code}; check the bot token, "
            "allowed user ID and whether the owner has sent /start to the bot."
        ) from None
    except (OSError, urllib.error.URLError, http.client.HTTPException):
        raise ValueError("Could not reach Telegram API (network error or timeout).") from None
    except ValueError:
        raise ValueError("Telegram API returned an invalid JSON response.") from None
    if not isinstance(result, dict) or result.get("ok") is not True:
        raise ValueError("Telegram API did not confirm delivery (ok=true expected).")


def main() -> int:
    try:
        send_preview()
    except ValueError as error:
        print(f"Telegram preview failed: {error}", file=sys.stderr)
        return 1
    print("Telegram preview sent to the configured owner.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
