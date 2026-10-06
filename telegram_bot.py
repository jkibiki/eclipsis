import logging
import os
import time
from dataclasses import dataclass
from typing import Any

import httpx
from dotenv import load_dotenv

load_dotenv()

logger = logging.getLogger("telegram_bot")
MAX_MESSAGE_LENGTH = 3900


class BackendError(Exception):
    pass


class TelegramApiError(Exception):
    pass


@dataclass(frozen=True)
class Settings:
    token: str
    allowed_user_id: int
    backend_base_url: str

    @classmethod
    def from_env(cls) -> "Settings":
        token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
        raw_user_id = os.getenv("TELEGRAM_ALLOWED_USER_ID", "").strip()
        if not token:
            raise ValueError("TELEGRAM_BOT_TOKEN is required")
        if not raw_user_id.isascii() or not raw_user_id.isdigit():
            raise ValueError(
                "TELEGRAM_ALLOWED_USER_ID must be a numeric ID"
            ) from None
        allowed_user_id = int(raw_user_id)
        if allowed_user_id <= 0:
            raise ValueError("TELEGRAM_ALLOWED_USER_ID must be greater than zero")
        backend_base_url = os.getenv(
            "BACKEND_BASE_URL", "http://127.0.0.1:8000"
        ).rstrip("/")
        try:
            parsed_url = httpx.URL(backend_base_url)
        except httpx.InvalidURL:
            raise ValueError("BACKEND_BASE_URL must be an HTTP(S) URL") from None
        if parsed_url.scheme not in {"http", "https"} or not parsed_url.host:
            raise ValueError("BACKEND_BASE_URL must be an HTTP(S) URL")
        return cls(token, allowed_user_id, backend_base_url)


class BackendClient:
    def __init__(
        self, base_url: str, client: httpx.Client | None = None
    ) -> None:
        self.client = client or httpx.Client(base_url=base_url, timeout=10)

    def _get_json(self, path: str) -> dict[str, Any]:
        try:
            response = self.client.get(path)
        except httpx.RequestError:
            raise BackendError(
                "Backend niedostępny; sprawdź jego adres i stan."
            ) from None
        if response.status_code >= 400:
            raise BackendError(f"Backend zwrócił błąd HTTP {response.status_code}.")
        try:
            payload = response.json()
        except ValueError:
            raise BackendError("Backend zwrócił nieprawidłową odpowiedź.") from None
        if not isinstance(payload, dict):
            raise BackendError("Backend zwrócił nieprawidłową odpowiedź.")
        return payload

    def health(self) -> str:
        payload = self._get_json("/health")
        if payload.get("status") != "ok":
            raise BackendError("Backend nie zgłasza gotowości.")
        service = payload.get("service")
        return f"Backend działa{f' ({service})' if service else ''}."

    def portfolio(self) -> dict[str, Any]:
        return self._get_list("/portfolio", "portfela")

    def watchlist(self) -> dict[str, Any]:
        return self._get_list("/watchlist", "watchlisty")

    def _get_list(self, path: str, resource: str) -> dict[str, Any]:
        payload = self._get_json(path)
        total, items = payload.get("total"), payload.get("items")
        if (
            not isinstance(total, int)
            or isinstance(total, bool)
            or total < 0
            or not isinstance(items, list)
            or total != len(items)
            or not all(isinstance(item, dict) for item in items)
        ):
            raise BackendError(f"Backend zwrócił nieprawidłową listę {resource}.")
        return payload


class TelegramClient:
    def __init__(self, token: str) -> None:
        self.base_url = f"https://api.telegram.org/bot{token}"
        self.client = httpx.Client(timeout=httpx.Timeout(40, connect=10))

    def _call(self, method: str, data: dict[str, Any]) -> Any:
        try:
            response = self.client.post(f"{self.base_url}/{method}", json=data)
        except httpx.RequestError:
            raise TelegramApiError("Telegram API is unavailable") from None
        if response.status_code >= 400:
            raise TelegramApiError(
                f"Telegram API returned HTTP {response.status_code}"
            )
        try:
            payload = response.json()
        except ValueError:
            raise TelegramApiError("Telegram API returned invalid JSON") from None
        if not isinstance(payload, dict) or payload.get("ok") is not True:
            raise TelegramApiError("Telegram API rejected the request")
        return payload.get("result")

    def get_updates(self, offset: int | None) -> list[dict[str, Any]]:
        result = self._call(
            "getUpdates",
            {"timeout": 25, **({"offset": offset} if offset is not None else {})},
        )
        if not isinstance(result, list) or not all(
            isinstance(update, dict) for update in result
        ):
            raise TelegramApiError("Telegram API returned invalid updates")
        return result

    def send_message(self, chat_id: int, text: str) -> None:
        self._call("sendMessage", {"chat_id": chat_id, "text": text})


def _clean_text(value: Any, limit: int = 160) -> str:
    return str(value).replace("\r", " ").replace("\n", " ")[:limit]


def _format_list(payload: dict[str, Any], portfolio: bool) -> str:
    items = payload["items"]
    total = payload["total"]
    label = "Portfel" if portfolio else "Watchlista"
    if not items:
        return f"{label} jest pusta — brak danych."

    lines = [f"{label} ({total}):"]
    for item in items[:50]:
        symbol = _clean_text(item.get("symbol", ""))
        name = _clean_text(item.get("name", ""))
        prefix = f"{symbol} — {name}" if name else symbol
        if portfolio:
            required = ("quantity", "avg_purchase_price", "currency")
            if not symbol or any(field not in item for field in required):
                raise BackendError("Backend zwrócił niekompletną pozycję portfela.")
            line = (
                f"{prefix}: {_clean_text(item['quantity'])}, średnia "
                f"{_clean_text(item['avg_purchase_price'])} "
                f"{_clean_text(item['currency'], 3)}"
            )
        else:
            if not symbol:
                raise BackendError("Backend zwrócił niekompletny wpis watchlisty.")
            asset_type = _clean_text(item.get("asset_type") or "", 30)
            reason = _clean_text(item.get("reason") or "", 100)
            line = f"{prefix}{f' ({asset_type})' if asset_type else ''}"
            if reason:
                line += f" — {reason}"
        if sum(map(len, lines)) + len(line) + 1 > MAX_MESSAGE_LENGTH - 80:
            break
        lines.append(line)

    shown = len(lines) - 1
    if shown < total:
        lines.append(f"Pokazano {shown} z {total} pozycji.")
    return "\n".join(lines)


def handle_message(
    message: dict[str, Any],
    allowed_user_id: int,
    backend: BackendClient,
    telegram: TelegramClient,
) -> None:
    user = message.get("from")
    chat = message.get("chat")
    text = message.get("text")
    if (
        not isinstance(user, dict)
        or not isinstance(chat, dict)
        or not isinstance(text, str)
    ):
        return
    text = text.strip()
    if not text:
        return

    chat_id = chat.get("id")
    if not isinstance(chat_id, int):
        return
    if user.get("id") != allowed_user_id:
        telegram.send_message(chat_id, "Brak autoryzacji.")
        return
    if chat.get("type") != "private":
        telegram.send_message(chat_id, "Dla bezpieczeństwa użyj bota w prywatnej rozmowie.")
        return

    command = text.strip().split(maxsplit=1)[0].split("@", maxsplit=1)[0].lower()
    try:
        if command == "/start":
            answer = (
                "Eclipsis jest gotowy. Komendy: /health, /portfolio, /watchlist."
            )
        elif command == "/health":
            answer = backend.health()
        elif command == "/portfolio":
            answer = _format_list(backend.portfolio(), portfolio=True)
        elif command == "/watchlist":
            answer = _format_list(backend.watchlist(), portfolio=False)
        else:
            answer = "Nieznana komenda. Dostępne: /health, /portfolio, /watchlist."
    except BackendError as exc:
        answer = f"Błąd backendu: {exc}"
    telegram.send_message(chat_id, answer[:MAX_MESSAGE_LENGTH])


def run_polling(settings: Settings) -> None:
    telegram = TelegramClient(settings.token)
    backend = BackendClient(settings.backend_base_url)
    offset = None
    logger.info("Starting Telegram long polling")
    while True:
        try:
            updates = telegram.get_updates(offset)
        except TelegramApiError:
            logger.warning("Telegram polling failed; retrying")
            time.sleep(5)
            continue
        for update in updates:
            update_id = update.get("update_id")
            if isinstance(update_id, int):
                offset = update_id + 1
            message = update.get("message")
            if isinstance(message, dict):
                try:
                    handle_message(
                        message, settings.allowed_user_id, backend, telegram
                    )
                except TelegramApiError:
                    logger.warning("Unable to send Telegram response")
                except Exception:
                    logger.error("Unable to process Telegram update")


def main() -> None:
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    try:
        settings = Settings.from_env()
    except ValueError as exc:
        raise SystemExit(f"Telegram configuration error: {exc}") from None
    run_polling(settings)


if __name__ == "__main__":
    main()
