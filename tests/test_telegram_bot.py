import httpx
import pytest

from telegram_bot import BackendClient, BackendError, Settings, handle_message


class FakeBackend:
    def __init__(self, response=None, error=None):
        self.response = response
        self.error = error
        self.calls = []

    def health(self):
        self.calls.append("health")
        if self.error:
            raise self.error
        return "Backend działa."

    def portfolio(self):
        self.calls.append("portfolio")
        if self.error:
            raise self.error
        return self.response or {
            "total": 1,
            "items": [
                {
                    "symbol": "VWCE",
                    "quantity": "10.000000",
                    "avg_purchase_price": "108.00",
                    "currency": "EUR",
                }
            ],
        }

    def watchlist(self):
        self.calls.append("watchlist")
        if self.error:
            raise self.error
        return self.response or {"total": 1, "items": [{"symbol": "VWCE"}]}


class FakeTelegram:
    def __init__(self):
        self.messages = []

    def send_message(self, chat_id, text):
        self.messages.append((chat_id, text))


def telegram_message(text="/start", user_id=42, chat_type="private"):
    return {
        "from": {"id": user_id},
        "chat": {"id": 100, "type": chat_type},
        "text": text,
    }


def test_unauthorized_user_is_rejected_without_backend_call():
    backend = FakeBackend()
    telegram = FakeTelegram()

    handle_message(telegram_message("/portfolio", user_id=7), 42, backend, telegram)

    assert telegram.messages == [(100, "Brak autoryzacji.")]
    assert backend.calls == []


def test_commands_cover_start_health_portfolio_and_watchlist():
    backend = FakeBackend()
    telegram = FakeTelegram()
    for command in ("/start", "/health", "/portfolio", "/watchlist"):
        handle_message(telegram_message(command), 42, backend, telegram)

    assert len(telegram.messages) == 4
    assert telegram.messages[0][1].startswith("Eclipsis jest gotowy.")
    assert telegram.messages[1][1] == "Backend działa."
    assert telegram.messages[2][1] == (
        "Portfel (1):\nVWCE: 10.000000, średnia 108.00 EUR"
    )
    assert telegram.messages[3][1] == "Watchlista (1):\nVWCE"
    assert backend.calls == ["health", "portfolio", "watchlist"]


def test_empty_data_is_explicit_and_private_chat_is_required():
    backend = FakeBackend({"total": 0, "items": []})
    telegram = FakeTelegram()
    handle_message(telegram_message("/portfolio"), 42, backend, telegram)
    handle_message(telegram_message("/watchlist"), 42, backend, telegram)
    handle_message(
        telegram_message("/portfolio", chat_type="group"), 42, backend, telegram
    )

    assert telegram.messages == [
        (100, "Portfel jest pusta — brak danych."),
        (100, "Watchlista jest pusta — brak danych."),
        (100, "Dla bezpieczeństwa użyj bota w prywatnej rozmowie."),
    ]


def test_backend_failures_are_reported_to_user():
    backend = FakeBackend(error=BackendError("Backend niedostępny."))
    telegram = FakeTelegram()

    handle_message(telegram_message("/health"), 42, backend, telegram)

    assert telegram.messages[0][1] == "Błąd backendu: Backend niedostępny."


def test_settings_require_token_and_numeric_user_id(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-token")
    monkeypatch.setenv("TELEGRAM_ALLOWED_USER_ID", "42")
    monkeypatch.setenv("BACKEND_BASE_URL", "https://backend.example")

    assert Settings.from_env() == Settings("test-token", 42, "https://backend.example")

    monkeypatch.setenv("TELEGRAM_ALLOWED_USER_ID", "not-an-id")
    with pytest.raises(ValueError, match="TELEGRAM_ALLOWED_USER_ID"):
        Settings.from_env()
    monkeypatch.setenv("TELEGRAM_ALLOWED_USER_ID", "42")
    monkeypatch.setenv("BACKEND_BASE_URL", "http://")
    with pytest.raises(ValueError, match="BACKEND_BASE_URL"):
        Settings.from_env()


def test_backend_client_rejects_invalid_response_and_http_errors():
    with httpx.Client(
        base_url="http://backend",
        transport=httpx.MockTransport(
            lambda request: httpx.Response(200, text="not json")
        ),
    ) as invalid_json:
        backend = BackendClient("http://backend", client=invalid_json)
        with pytest.raises(BackendError, match="nieprawidłową odpowiedź"):
            backend.health()

    with httpx.Client(
        base_url="http://backend",
        transport=httpx.MockTransport(
            lambda request: httpx.Response(503, json={"detail": "Unavailable"})
        ),
    ) as unavailable:
        backend = BackendClient("http://backend", client=unavailable)
        with pytest.raises(BackendError, match="HTTP 503"):
            backend.health()


def test_backend_client_rejects_malformed_list_contract():
    response = httpx.Response(
        200, json={"total": 1, "items": []}, request=httpx.Request("GET", "/")
    )
    with httpx.Client(
        base_url="http://backend",
        transport=httpx.MockTransport(lambda request: response),
    ) as client:
        backend = BackendClient("http://backend", client=client)
        with pytest.raises(BackendError, match="nieprawidłową listę portfela"):
            backend.portfolio()
