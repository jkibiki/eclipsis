# Schemat bazy danych

> **Status:** propozycja schematu PostgreSQL. Migracje i szczegóły typów należy dostosować do przyjętego modelu portfela oraz źródeł danych. Poniższy szkic nie jest jeszcze migracją produkcyjną.

## Zasady modelowania

- PostgreSQL jest trwałym źródłem prawdy; cache można odtworzyć.
- Kwoty, ceny, kursy i ilości przechowujemy jako `NUMERIC`, nie `FLOAT`.
- Czas przechowujemy w UTC (`TIMESTAMPTZ`); walutę jako kod ISO.
- Każdy walor wskazujemy przez wewnętrzny `instrument_id`; symbol sam w sobie nie musi być unikalny globalnie (rynek/identyfikator dostawcy ma znaczenie).
- Zapis akcji użytkownika i zmiana domenowa odbywają się w transakcji.

## Tabele

| Tabela | Rola | Kluczowe pola |
|---|---|---|
| `app_users` | Autoryzowani użytkownicy | `id`, `telegram_user_id` (UNIQUE), `created_at`, `is_active` |
| `user_settings` | Preferencje użytkownika | `user_id` (PK/FK), `base_currency`, `timezone`, `alert_threshold_pct`, `updated_at` |
| `instruments` | Instrumenty finansowe | `id`, `symbol`, `name`, `asset_type`, `exchange`, `currency`, `provider`, `provider_symbol`, `active` |
| `watchlist_items` | Obserwowane walory | `id`, `user_id`, `instrument_id`, `created_at`; UNIQUE (`user_id`,`instrument_id`) |
| `portfolio_transactions` | Księga transakcji (zalecany model) | `id`, `user_id`, `instrument_id`, `transaction_type`, `quantity`, `unit_price`, `currency`, `occurred_at`, `created_at` |
| `market_quotes` | Historyczne obserwacje cen | `id`, `instrument_id`, `price`, `currency`, `observed_at`, `fetched_at`, `source`; indeks (`instrument_id`,`observed_at`) |
| `fx_rates` | Kursy walut | `id`, `base_currency`, `quote_currency`, `rate`, `observed_at`, `fetched_at`, `source` |
| `conversations` | Rozmowy | `id`, `user_id`, `telegram_chat_id`, `created_at`, `last_activity_at` |
| `conversation_messages` | Historia wiadomości | `id`, `conversation_id`, `telegram_message_id`, `role`, `content`, `created_at`; UNIQUE dla identyfikatora aktualizacji/wiadomości |
| `pending_actions` | Oczekujące propozycje zmian | `id`, `user_id`, `action_type`, `payload` (JSONB), `summary`, `status`, `expires_at`, `created_at`, `confirmed_at` |
| `executed_actions` | Dziennik wykonania | `id`, `pending_action_id`, `user_id`, `action_type`, `result`, `data_before` (JSONB), `data_after` (JSONB), `executed_at`, `error_code` |
| `scheduled_jobs` | Stan zadań okresowych | `id`, `job_type`, `status`, `scheduled_at`, `started_at`, `finished_at`, `attempts`, `error_code` |
| `reports` | Wygenerowane raporty (opcjonalne) | `id`, `user_id`, `report_type`, `content`, `data_as_of`, `created_at` |

### Pozycje portfela

Preferowanym źródłem jest `portfolio_transactions`; bieżące pozycje wylicza Portfolio Service, uwzględniając `buy`, `sell`, ewentualne opłaty i akcje korporacyjne. Wczesny MVP może użyć tabeli `portfolio_positions` z ręcznie wpisaną ilością i ceną nabycia, ale nie należy równolegle traktować obu modeli jako niezależnego źródła prawdy. Wybór wymaga decyzji produktowej.

## Relacje

```text
app_users ─┬─ 1:N ─ watchlist_items ─ N:1 ─ instruments ─ 1:N ─ market_quotes
           ├─ 1:1 ─ user_settings
           ├─ 1:N ─ portfolio_transactions ─ N:1 ─ instruments
           ├─ 1:N ─ conversations ─ 1:N ─ conversation_messages
           ├─ 1:N ─ pending_actions ─ 0:1 ─ executed_actions
           └─ 1:N ─ reports
```

## Ograniczenia i indeksy

- `UNIQUE (telegram_user_id)`; unikalny symbol uwzględnia rynek/provider według uzgodnionej polityki.
- `CHECK (quantity > 0)` i kontrola dozwolonych typów transakcji.
- `CHECK (price > 0)` oraz walidacja kodu waluty w warstwie aplikacji lub przez referencyjną tabelę.
- Unikalny klucz idempotencji dla aktualizacji Telegrama oraz wykonania `pending_action_id`.
- Indeksy na kluczach obcych, `market_quotes(instrument_id, observed_at DESC)`, zadaniach po statusie i czasie oraz akcjach po `user_id/status`.
- `pending_actions.status`: `pending`, `approved`, `rejected`, `expired`, `failed`. Dozwolone przejścia muszą być wymuszone przez warstwę domenową.

## Przykładowy fragment SQL

```sql
CREATE TABLE instruments (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    symbol TEXT NOT NULL,
    name TEXT,
    asset_type TEXT NOT NULL,
    exchange TEXT,
    currency CHAR(3) NOT NULL,
    provider TEXT,
    provider_symbol TEXT,
    active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (provider, provider_symbol)
);

CREATE TABLE market_quotes (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    instrument_id BIGINT NOT NULL REFERENCES instruments(id),
    price NUMERIC(24, 8) NOT NULL CHECK (price > 0),
    currency CHAR(3) NOT NULL,
    observed_at TIMESTAMPTZ NOT NULL,
    fetched_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    source TEXT NOT NULL
);

CREATE INDEX market_quotes_latest
    ON market_quotes (instrument_id, observed_at DESC);
```

## Retencja, audyt i kopie

- Nie kasuj historii transakcji ani dziennika zatwierdzonych operacji bez jawnej polityki.
- Historia rozmów może mieć krótszą retencję; raporty i wyceny powinny mieć odrębne zasady.
- Kopie zapasowe PostgreSQL przechowuj poza Raspberry Pi, szyfruj i okresowo testuj odtworzenie.
- Nie przechowuj tokenów bota, kluczy API ani surowych danych uwierzytelniających w tabelach aplikacyjnych.

