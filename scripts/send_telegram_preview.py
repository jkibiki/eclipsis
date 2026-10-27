"""Send a fictional formatting sample using the existing bot, without app services."""

import html
import http.client
import json
import os
import re
import sys
import urllib.error
import urllib.request

from services.telegram_formatting import format_ask_messages


SAMPLE = """### Przykładowy raport — dane fikcyjne

* **Portfel:** 12 345,67 PLN
* **Zmiana:** +1,23%
* To jest *test formatowania*, nie rekomendacja inwestycyjna.

`VWCE.DE | 10 szt. | 123,45 EUR`
[Przykładowe źródło](https://example.com)
"""


def required_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise ValueError(f"Missing required environment variable: {name}")
    return value


def send_preview() -> None:
    token = required_env("TELEGRAM_BOT_TOKEN")
    chat_id = required_env("TELEGRAM_ALLOWED_USER_ID")
    if not re.fullmatch(r"[1-9][0-9]*", chat_id):
        raise ValueError(
            "TELEGRAM_ALLOWED_USER_ID must be a positive numeric user ID, not a group/chat name."
        )
    branch = required_env("GITHUB_REF_NAME")
    sha = required_env("GITHUB_SHA")
    actor = os.environ.get("GITHUB_TRIGGERING_ACTOR", "").strip() or required_env("GITHUB_ACTOR")
    header = (
        "🧪 PREVIEW — TEST\n"
        f"Branch: <code>{html.escape(branch)}</code>\n"
        f"Commit: <code>{html.escape(sha[:7])}</code>\n"
        f"Actor: <code>{html.escape(actor)}</code>\n\n"
    )
    text = header + "\n".join(format_ask_messages(SAMPLE))
    payload = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_notification": True,
        "disable_web_page_preview": True,
    }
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
