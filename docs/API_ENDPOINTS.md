# API Eclipsis (FastAPI)

> **Status:** dokument opisuje zarówno dostępne endpointy MVP, jak i planowany kontrakt. W MVP głównym interfejsem jest Telegram; bot pollingowy korzysta z HTTP API, które nie jest hostingiem dashboardu.

## Konwencje

- Prefiks: `/api/v1`.
- JSON UTF-8, kwoty i ilości jako dziesiętne ciągi znaków.
- Zasoby wymagające użytkownika są ograniczone do tożsamości ustalonej przez aplikację, nigdy przez dowolne `user_id` z body.
- Mutacje portfela i ustawień tworzą propozycję; nie zapisują od razu.
- Telegram polling może działać bez publicznego endpointu webhook. Jeśli użyty zostanie webhook, wymagaj TLS i weryfikacji `X-Telegram-Bot-Api-Secret-Token`.

## Dostępne endpointy MVP

Backend udostępnia obecnie `GET /health`, `GET /portfolio` oraz CRUD watchlisty:

| Metoda | Ścieżka | Zastosowanie |
|---|---|---|
| `GET` | `/watchlist` | Lista obserwowanych, uporządkowana po symbolu |
| `POST` | `/watchlist` | Dodanie symbolu i opcjonalnych pól `name`, `asset_type`, `reason` |
| `GET` | `/watchlist/{symbol}` | Odczyt wpisu |
| `PATCH` | `/watchlist/{symbol}` | Częściowa edycja pól `name`, `asset_type`, `reason` |
| `DELETE` | `/watchlist/{symbol}` | Usunięcie wpisu |

`GET /watchlist` zwraca `{"total": 0, "items": []}` dla pustej listy. Symbole są normalizowane do wielkich liter; powtórny `POST` zwraca `409`, nieznany symbol przy edycji/usunięciu zwraca `404`, a nieprawidłowe dane `422`. `PATCH` akceptuje `null` dla opcjonalnych pól, aby je wyczyścić.

## Endpointy planowane

| Metoda | Ścieżka | Zastosowanie |
|---|---|---|
| `GET` | `/health/live` | Proces odpowiada; bez ujawniania konfiguracji |
| `GET` | `/health/ready` | Gotowość aplikacji i połączenia z bazą |
| `POST` | `/api/v1/telegram/webhook` | Aktualizacja Telegrama, tylko gdy wdrożono webhook |
| `GET` | `/api/v1/portfolio` | Podsumowanie i pozycje użytkownika |
| `GET` | `/api/v1/watchlist` | Lista obserwowanych instrumentów |
| `GET` | `/api/v1/instruments/search?q=...` | Wyszukiwanie instrumentów w dostępnych źródłach/lokalnym katalogu |
| `GET` | `/api/v1/quotes/{instrument_id}` | Ostatnia znana cena i czas jej obserwacji |
| `POST` | `/api/v1/actions/proposals` | Walidacja i utworzenie oczekującej propozycji |
| `GET` | `/api/v1/actions/proposals/{action_id}` | Stan, podsumowanie i termin ważności propozycji |
| `POST` | `/api/v1/actions/proposals/{action_id}/confirm` | Potwierdzenie; wymaga uwierzytelnionej, właścicielskiej akcji |
| `POST` | `/api/v1/actions/proposals/{action_id}/cancel` | Anulowanie propozycji |
| `GET` | `/api/v1/settings` | Ustawienia użytkownika |
| `PATCH` | `/api/v1/settings` | Utworzenie propozycji zmiany ustawień, z potwierdzeniem |
| `GET` | `/api/v1/reports/latest` | Ostatni raport wygenerowany dla użytkownika |

API nie udostępnia publicznego endpointu wykonującego dowolny SQL, prompt ani komendę shell. Wewnętrzne endpointy nie zastępują weryfikacji Telegram `user_id`.

## Przykład propozycji

```http
POST /api/v1/actions/proposals
Content-Type: application/json
```

```json
{
  "action_type": "portfolio.add",
  "instrument": "VWCE",
  "quantity": "10",
  "unit_price": "108.00",
  "currency": "EUR"
}
```

Przykładowa odpowiedź `201 Created`:

```json
{
  "id": "act_01...",
  "status": "pending",
  "summary": "Dodać 10 VWCE po 108.00 EUR?",
  "warnings": ["Ostatnia znana cena: 110.50 EUR; dane z 2026-10-01T10:00:00Z"],
  "expires_at": "2026-10-01T12:59:22Z"
}
```

Potwierdzenie wymaga uwierzytelnienia użytkownika i klucza idempotencji. Serwer sprawdza właściciela, status, termin ważności i ponownie waliduje dane. Nie wykonuje powtórnej operacji po ponowieniu tej samej prośby.

## Błędy

Stosuj standardowy format błędu, np.:

```json
{
  "error": {
    "code": "ACTION_EXPIRED",
    "message": "Propozycja wygasła; utwórz ją ponownie."
  }
}
```

Planowane kody: `VALIDATION_ERROR` (422), `UNAUTHENTICATED` (401), `FORBIDDEN` (403), `NOT_FOUND` (404), `ACTION_EXPIRED`/`ACTION_ALREADY_HANDLED` (409), `PROVIDER_UNAVAILABLE` (503), `INTERNAL_ERROR` (500). Nie zwracaj sekretów ani tracebacków.

## Operacyjnie

- Ogranicz rozmiar body, częstotliwość żądań i czas wykonania.
- Healthcheck nie może zawierać tokenów, connection stringów ani pełnych szczegółów infrastruktury.
- Nie loguj nagłówków autoryzacyjnych ani całej treści prywatnych rozmów.
- FastAPI powinno generować OpenAPI; kontrakt wdrożeniowy należy testować razem z handlerami i warstwą domenową.
