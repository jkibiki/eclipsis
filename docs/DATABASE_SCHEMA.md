# Schemat bazy danych

> **Status:** propozycja schematu PostgreSQL dla asystenta briefingowo-analitycznego. Poniższy szkic nie jest migracją produkcyjną ani opisem wszystkich istniejących modeli ORM.

## Zakres

Model wspiera codzienny briefing Telegram, portfolio-aware Q&A oraz pamięć rozmów i tez. Portfel jest źródłem kontekstu. Aktywne tabele obejmują `portfolios`, `transactions`, `watched_instruments`, `price_history`, `briefings` i `logs`. Nazwy docelowe poniżej wymagają mapowania, a nie równoległego wdrożenia dwóch źródeł prawdy. Historyczna propozycja `reports` poniżej odpowiada dziś artefaktom w `briefings`, nie usuwanemu modelowi legacy.

## Audyt aktualnej bazy (2026-11-02)

Sprawdzone przez SSH na Pi: schemat `public`, dokładne `COUNT(*)` w transakcji
READ ONLY oraz odwołania w kodzie. Liczności są jednorazowym pomiarem, nie
bieżącym monitoringiem. Pomiar przed usunięciem legacy obejmował 12 tabel; większość nazw w docelowym
szkicu poniżej nie oznacza istniejących tabel.

| Tabela | Wiersze | Stan i wykorzystanie |
|---|---:|---|
| `instruments` | 26 | Aktywny katalog, API, ceny i briefingi |
| `portfolios` | 14 | Aktywny portfel, wyceny i kontekst |
| `watched_instruments` | 1 | Aktywna watchlista |
| `price_history` | 523 | Aktywna historia notowań dostawców i FX |
| `briefings` | 241 | Aktywne artefakty i historia briefingów |
| `briefing_instruments` | 422 | Aktywne powiązania/snapshoty briefingów |
| `api_usage` | 18 | Aktywne liczniki i blokada rejestru Gemini |
| `gemini_usage_events` | 311 | Aktywny audyt prób Gemini i budżetu Search |
| `logs` | 1920 | Aktywne logi aplikacji; także audyt routingu NL |
| `transactions` | 0 | Pusta, ale aktywna: CRUD `/transactions`, aktualizacja portfela, ochrona historii |
| `price_observations` | 0 | Legacy OHLC: brak produkcyjnego zapisu/odczytu cen; nadal sprawdzana przy usuwaniu instrumentu |
| `reports` | 0 | Nieaktywny model `Report`: brak produkcyjnych czytelników/pisarzy; treści briefingów są w `briefings` |

`transactions` nie jest nieużywaną tabelą tylko dlatego, że obecnie nie ma
w niej rekordów. Powyższy pomiar jest stanem sprzed migracji opisanej poniżej.

## Usunięcie legacy (2026-11-02)

Modele `Report` i `PriceObservation` zostały usunięte. `init_db()` uruchamia
idempotentne `drop_unused_legacy_tables()` przed tworzeniem aktywnych tabel.
Usuwa wyłącznie puste `reports` i `price_observations`, bez `CASCADE`.
Najpierw sprawdza obie tabele; jakikolwiek rekord przerywa migrację przed
usunięciem którejkolwiek z nich. PostgreSQL blokuje istniejące tabele na czas
kontroli i usunięcia, z limitem oczekiwania na blokadę 5 s; błąd wycofuje transakcję.
Inne instalacje z danymi wymagają osobnej decyzji o eksporcie/migracji, nie
automatycznego kasowania. Przed wdrożeniem należy wykonać kopię bazy.

Historia cen i ochrona usuwania instrumentów używają `price_history`, a treści
raportów `briefings`. Pole `price_observations` w odpowiedzi raportu FX jest
listą obserwacji, nie tabelą bazy, i pozostaje bez zmian. Ponowne uruchomienie
aplikacji nie odtwarza usuniętych tabel.

Po wdrożeniu `55cb3aa` odczyt przez SSH potwierdził 10 aktywnych tabel
w schemacie `public`, bez `reports` i `price_observations`. API i bot działają.

## Precyzja finansowa portfela i transakcji

Ilości i ceny jednostkowe przyjmują najwyżej cztery miejsca po przecinku:
`portfolios.quantity` i `transactions.quantity` to `NUMERIC(13,4)`,
`portfolios.avg_purchase_price` i `transactions.price` to `NUMERIC(17,4)`.
Zakres części całkowitej pozostaje bez zmian. API odrzuca piąte istotne
miejsce zamiast po cichu zaokrąglać. `transactions.total` pozostaje
`NUMERIC(18,2)`; sumy pieniężne są zaokrąglane do groszy, a średnia cena
do czterech miejsc. Notowania dostawców zachowują większą precyzję.

`init_db()` uruchamia idempotentne `upgrade_financial_precision`. PostgreSQL
blokuje obie tabele na czas sprawdzenia i zmiany typów. Jeśli istnieją dane
z istotnymi cyframi poza czwartym miejscem, migracja przerywa transakcję
i wymaga jawnej decyzji operatora; nie obcina ich automatycznie. Przed
wdrożeniem należy wykonać kopię bazy. SQLite nie egzekwuje deklarowanej skali;
testy migracji muszą dodatkowo przejść na PostgreSQL.

## Równoległa księga portfela v2 (eksperymentalna)

`portfolio_ledger_events` jest nową, addytywną tabelą i na tym etapie nie
zastępuje `portfolios` ani `transactions`. Zdarzenia przechowują typ, symbol,
brokera i typ rachunku STANDARD/IKE, ilość/cenę lub kwotę dywidendy, prowizję, podatek, walutę, zapisany kurs do
waluty bazowej, czas zdarzenia i notatki. `init_db()` tworzy ją przez
`Base.metadata.create_all` i addytywnie uzupełnia kolumny kosztów/podatku
przez `upgrade_portfolio_ledger`.

`services/portfolio_ledger.py` wylicza projekcję FIFO z zapisanych zdarzeń.
Prowizje i opłaty przewalutowania zakupu zwiększają koszt partii; opłaty sprzedaży
zmniejszają wynik realizowany; dywidenda raportuje kwotę netto. Kurs FX jest
jawnie wymagany dla zdarzeń spoza `BASE_CURRENCY` (domyślnie PLN), a każde
wyliczenie przelicza wartości historyczne po kursie zapisanym przy zdarzeniu.
Pozostałe ilości i baza kosztowa są odtwarzalne z księgi; nie są drugim
niezależnym źródłem prawdy.

Księga obsługuje BUY, SELL i DIVIDEND; zaczyna się od pierwszego zakupu,
bez salda otwarcia. Import CSV opisano w [API](API_ENDPOINTS.md#initial-load-csv).
Nie wycenia pozycji po aktualnych notowaniach i nie oblicza
zobowiązania podatkowego. BUY/SELL nie mają pola podatku w kontrakcie API/CSV;
potrącenie dywidendy może być zapisane z wyciągu lub odtworzone z kwoty netto.
Nie obsługuje jeszcze korekt/odwróceń, gotówki, przewalutowania jako
osobnego przepływu ani korporacyjnych zmian ilości (split/scalenie). Do czasu
importu, uzgodnienia i osobnej decyzji o przełączeniu stary interfejs portfela
pozostaje bez zmian.

`init_db()` usuwa dawny wariant OPENING_BALANCE z ograniczeń PostgreSQL.
Jeśli takie wpisy już istnieją, aktualizacja przerywa się bez ich usuwania:
wymagane jest jawne zastąpienie ich historią rzeczywistych zakupów. Nowe tabele
na SQLite również odrzucają ten typ; dla dawnych tabel SQLite import/API oraz
projekcja odrzucają go, bez automatycznej przebudowy tabel.

Prowizja API `commission_amount` jest przechowywana w dawnej kolumnie
`fee_amount`; jej waluta i kurs mają nowe nullable kolumny
`commission_currency`/`commission_fx_rate_to_base`. Dla wcześniejszych wpisów
NULL oznacza dotychczasową walutę/kurs zdarzenia. Osobna opłata przewalutowania:
`fx_fee_amount` (domyślnie 0), `fx_fee_currency` i `fx_fee_rate_to_base`.
Nie zgadujemy historycznej części kosztu związanej z przewalutowaniem.
Migracja zachowuje stare kwoty, również wcześniej zapisane podatki BUY/SELL.

`tax_source` rozróżnia `reported` (domyślnie dla dawnych danych) i
`estimated_from_net`; `withholding_rate` przechowuje stawkę rekonstrukcji.
Brutto i podatek są zapisywane po rekonstrukcji, netto jest ich różnicą.
Domyślne 19% obowiązuje jedynie dla wejścia netto w PLN na STANDARD;
na IKE domyślne potrącenie wynosi 0. Dla innych walut
wymagana jest jawna stawka. Zaokrąglenie brutto do groszy nie zastępuje
dokładnych danych brokera. Szczegóły kontraktu: [API](API_ENDPOINTS.md).

`portfolio_annual_taxes` przechowuje ręcznie ustalony podatek za rok:
`tax_year` (PK, jeden wpis na rok), `amount NUMERIC(18,2)`, walutę PLN,
notatki i czas utworzenia. Jest tworzona addytywnie przez `init_db()`.
Nie ma powiązania z konkretną sprzedażą/instrumentem; nie zmienia projekcji
FIFO ani potrąceń dywidend. To rejestr kwot rozliczenia rocznego, nie kalkulator
PIT ani historia płatności. Dawna kolumna zdarzeń `tax_amount` pozostaje
w bazie dla potrąceń dywidend i zachowania starszych danych.

`portfolio_cash_flows` jest append-only i przechowuje wpłaty, wypłaty oraz
płatności podatku (`direction`, opcjonalny `tax_year`, broker, typ rachunku,
kwotę, walutę, kurs do waluty bazowej, datę i notatki). Saldo gotówki wylicza
się z tej tabeli oraz BUY/SELL/DIVIDEND i opłat ledgera; nie jest utrzymywane
osobno. `TAX_PAYMENT` zmniejsza saldo i przypisuje płatność do roku podatkowego,
ale nie jest przepływem do inwestora w XIRR. Zewnętrzne DEPOSIT/WITHDRAWAL
wpływają na XIRR i wynik kwotowy.

Nowe API i CSV wymagają `broker` oraz `account_type` (STANDARD albo IKE).
FIFO jest grupowane po symbolu, brokerze i typie rachunku, bez wspólnych
partii między brokerami/typami. Nie ma dodatkowego rejestru brokerów ani IKZE.
Migracja dodaje nullable kolumny do istniejących wpisów bez zgadywania brokera
i typu: stare NULL pozostają osobną, nieprzypisaną grupą, widoczną w summary.
Nowa sprzedaż nie może korzystać z tej grupy. Codzienne ceny są pobierane,
jeśli dodatnia pozycja istnieje u choć jednego brokera lub na IKE.

## Zaimplementowane artefakty briefingów

Oprócz poniższego docelowego szkicu `models.py` definiuje już `briefings` i
`briefing_instruments`. Model legacy `Report` został usunięty.
`init_db()` tworzy aktywne tabele przez `Base.metadata.create_all` po kontroli
legacy opisanej powyżej; nie ma osobnego frameworka migracji.

`briefings` zawiera typ/zakres, opcjonalny instrument zakresu, `as_of`,
`generated_at`, status, tytuł, summary, `rendered_markdown`, JSON `payload`,
FK do wcześniejszego briefingu, nazwę modelu, wersję promptu oraz nullable
`delivery_channel`, `delivery_status`, `sent_at`. Czasy w DB to UTC bez strefy;
kontrakty Pydantic wymagają świadomych strefy czasów, zapis jest normalizowany do UTC.
Indeks wspiera wyszukiwanie poprzedniego raportu po typie/zakresie/instrumencie
i dacie. Historia jest dopisywana przez repozytorium, bez automatycznej retencji.

`briefing_instruments` zapisuje FK do raportu/instrumentu, `included_reason`
(`portfolio`/`watchlist`) i opcjonalną wagę Decimal w przedziale 0–1.
Unikalna jest trójka `(briefing_id, instrument_id, included_reason)`; oba
powody mogą współistnieć. Snapshot nie zmienia obecnego portfela/watchlisty.

Źródłem prawdy o treści jest wersjonowany `BriefingPayload` (`schema_version=1`)
w `briefing/storage_schemas.py`: punkty podsumowania, `source_briefing_ids`
i `items`. Elementy zawierają stabilny `item_key`, opcjonalny `instrument_id`,
typ, headline, fact_summary, importance, novelty (`new`/`updated`/`unchanged`),
opcjonalne confidence i event_at, source_refs oraz is_active. Klucz jest
unikalny w obrębie instrumentu/artefaktu. Referencje do źródeł są danymi
audytowymi, nie gwarancją weryfikacji faktów.

## Zaimplementowany rejestr Gemini (2026-10-17)

`gemini_usage_events` zapisuje pojedyncze proby adaptera Gemini: UUID,
`started_at`/`completed_at` (UTC bez strefy), model zadany i zwrocona wersje,
`request_id`, zrodlo (`api` lub `billing_baseline`), status
(`pending`/`success`/`error`/`imported`), HTTP, rodzaj bledu i latency_ms.
Nullable `input_tokens`, `output_tokens`, `thinking_tokens`, `total_tokens`,
`cached_tokens` zachowuja rozroznienie pomiaru i braku danych. Output nie
zawiera myslenia; w porownanym billingu oba byly rozliczane razem jako output.

`search_enabled`, nullable `search_queries` i nieujemne `search_units`
rozdzielaja wlaczenie narzedzia, pomiar odpowiedzi i konserwatywny lokalny
budzet. Nie zapisujemy tresci pytan, odpowiedzi ani zapytan Search.
Indeksy obejmuja czas i model. Historia pozostaje po wygasnieciu okna 30 dni.

`api_usage` nadal przechowuje dzienny licznik HTTP. Osobny wiersz
`service=gemini_search_ledger_lock`, `day=1970-01-01` sluzy wyłącznie jako
blokada transakcyjna wspolnych rezerwacji; nie jest dziennym zuzyciem.
Nowa tabela jest tworzona addytywnie przez `init_db()` lub przy pierwszym
uzyciu rejestru. Nie zmieniamy istniejacych tabel portfela ani briefingow.
Algorytm, ograniczenia i raport CLI: [LLM_ARCHITECTURE.md](LLM_ARCHITECTURE.md).

## Zasady modelowania (docelowe)

- PostgreSQL jest trwałym źródłem prawdy; cache można odtworzyć.
- Kwoty, ceny, kursy i ilości przechowujemy jako `NUMERIC`, nie `FLOAT`.
- Czas przechowujemy w UTC (`TIMESTAMPTZ`); walutę jako kod ISO.
- Każdy walor wskazujemy przez wewnętrzny `instrument_id`; symbol sam w sobie nie musi być unikalny globalnie (rynek/identyfikator dostawcy ma znaczenie).
- Zapis akcji użytkownika i zmiana domenowa odbywają się w transakcji.
- Snapshoty są wersjonowanymi pochodnymi danych, nie księgą portfela; zawsze wskazują źródło i czas.
- Dane użytkownika mają `user_id`; pamięć dodatkowo zakres rozmowy. LLM nie otrzymuje połączenia do bazy.
- Fakty rynkowe i obliczone ekspozycje przechowujemy oddzielnie od narracji oraz tez LLM.

## Tabele

| Tabela | Rola | Kluczowe pola |
|---|---|---|
| `app_users` | Autoryzowani użytkownicy | `id`, `telegram_user_id` (UNIQUE), `created_at`, `is_active` |
| `user_settings` | Preferencje użytkownika i briefingu | `user_id` (PK/FK), `base_currency`, `timezone` (IANA), `briefing_enabled`, `briefing_local_time`, `language`, `max_events`, `excluded_topics`, `memory_enabled`, `updated_at` |
| `instruments` | Instrumenty finansowe | `id`, `symbol`, `name`, `asset_type`, `exchange`, `currency`, `provider`, `provider_symbol`, `active` |
| `watchlist_items` | Obserwowane walory | `id`, `user_id`, `instrument_id`, `created_at`; UNIQUE (`user_id`,`instrument_id`) |
| `portfolio_positions` | Ręcznie utrzymywany kontekst MVP | `id`, `user_id`, `instrument_id`, `quantity`, `updated_at` |
| `portfolio_transactions` | Istniejący obszar transakcji; nie priorytet rozwoju | `id`, `user_id`, `instrument_id`, `transaction_type`, `quantity`, `unit_price`, `currency`, `occurred_at`, `created_at` |
| `market_quotes` | Historyczne obserwacje cen | `id`, `instrument_id`, `price`, `currency`, `observed_at`, `fetched_at`, `source`; indeks (`instrument_id`,`observed_at`) |
| `fx_rates` | Kursy walut | `id`, `base_currency`, `quote_currency`, `rate`, `observed_at`, `fetched_at`, `source` |
| `conversations` | Rozmowy | `id`, `user_id`, `telegram_chat_id`, `created_at`, `last_activity_at` |
| `conversation_messages` | Krótkoterminowa historia wiadomości | `id`, `conversation_id`, `telegram_message_id`, `role`, `content`, `created_at`, `expires_at`; UNIQUE (`conversation_id`, `telegram_message_id`) |
| `conversation_summaries` | Ograniczona pamięć krótkoterminowa | `id`, `user_id`, `conversation_id`, `summary`, `source_message_ids`, `as_of`, `expires_at`, `version` |
| `memory_items` | Wybrane długoterminowe ustalenia, nie pełny czat | `id`, `user_id`, `conversation_id` (NULL = jawny zakres użytkownika), `kind`, `content`, `source_refs`, `created_at`, `expires_at`, `status` |
| `thesis_records` | Tezy / rekomendacje robocze jako interpretacje | `id`, `user_id`, `conversation_id` (opcjonalne), `statement`, `author`, `instrument_ids`, `source_refs`, `created_at`, `review_after`, `expires_at`, `status`, `supersedes_id` |
| `portfolio_snapshots` | Stan portfela użyty w analizie | `id`, `user_id`, `as_of`, `created_at`, `base_currency`, `positions` (JSONB), `source_refs`, `data_status` |
| `etf_holdings_snapshots` | Skład ETF i jego pokrycie | `id`, `etf_instrument_id`, `as_of`, `fetched_at`, `source`, `holdings` (JSONB), `coverage_weight`, `data_status` |
| `exposure_snapshots` | Deterministyczne ekspozycje, w tym pośrednie | `id`, `portfolio_snapshot_id`, `holdings_snapshot_ids`, `exposures` (JSONB), `calculation_version`, `warnings` |
| `market_events` | Wyniki, newsy i kalendarz makro | `id`, `provider`, `external_id`, `event_type`, `title`, `fact_summary`, `status`, `event_at` (opcjonalne), `event_date`, `event_timezone`, `published_at`, `fetched_at`, `source_url`, `data_status` |
| `market_event_instruments` | Powiązania wydarzeń ze spółkami/ETF | `event_id`, `instrument_id`, `relation_type`, `source`; UNIQUE (`event_id`, `instrument_id`, `relation_type`) |
| `portfolio_event_relevance` | Ranking wydarzeń dla snapshotu | `event_id`, `portfolio_snapshot_id`, `exposure_snapshot_id`, `score`, `reason`, `rule_version`; UNIQUE (`event_id`, `portfolio_snapshot_id`, `rule_version`) |
| `pending_actions` | Oczekujące propozycje zmian | `id`, `user_id`, `action_type`, `payload` (JSONB), `summary`, `status`, `expires_at`, `created_at`, `confirmed_at` |
| `executed_actions` | Dziennik wykonania | `id`, `pending_action_id`, `user_id`, `action_type`, `result`, `data_before` (JSONB), `data_after` (JSONB), `executed_at`, `error_code` |
| `scheduled_jobs` | Stan zadań okresowych | `id`, `job_type`, `status`, `scheduled_at`, `started_at`, `finished_at`, `attempts`, `error_code` |
| `reports` | Dzienne briefingi i ich dostarczenie | `id`, `user_id`, `report_type`, `report_date` (lokalna), `timezone`, `portfolio_snapshot_id` (opcjonalne), `sections` (JSONB), `content`, `data_as_of`, `generated_at`, `status`, `warnings`, `context_refs`, `contract_version`, `delivered_at`, `telegram_message_ids`, `expires_at` |
| `thesis_assessments` | Porównania tez z nowymi danymi | `id`, `thesis_id`, `report_id` (opcjonalne), `event_ids`, `assessment`, `explanation`, `created_at`, `expires_at` |

### Pozycje portfela

MVP może bazować na istniejących ręcznych pozycjach `portfolios` (docelowo `portfolio_positions`). Jeżeli później pozycje będą wyliczane z transakcji, Portfolio Service pozostaje jedynym właścicielem tej logiki. Nie traktujemy obu modeli ani snapshotów jako niezależnych źródeł prawdy. Rozliczenia opłat/dywidend nie są warunkiem wdrożenia briefingu.

### Snapshoty i wydarzenia

Ekspozycja spółki w portfelu przez ETF to udział ETF w portfelu × udział spółki w ETF, liczony poza LLM z `NUMERIC`/Decimal. Snapshot przechowuje datę składu, źródło, pokrycie (np. tylko top holdings), walutę i brakujące wyceny. Niepełnego składu nie normalizujemy do 100% bez ostrzeżenia. JSONB jest dopuszczalne dla niezmiennego snapshotu MVP; relacje instrumentów i wydarzeń pozostają jawne.

Wydarzenia sektorowe/makro mogą mieć powiązania sektor/kraj zamiast konkretnej spółki. Relevance zapisuje również powód „watchlista”, który nie oznacza posiadanej ekspozycji. Data wydarzenia bez dokładnej godziny nie powinna być zapisywana jako zmyślona północ UTC.

## Relacje

```text
app_users ─┬─ 1:N ─ watchlist_items ─ N:1 ─ instruments ─ 1:N ─ market_quotes
           ├─ 1:1 ─ user_settings
           ├─ 1:N ─ portfolio_transactions ─ N:1 ─ instruments
           ├─ 1:N ─ portfolio_snapshots ─ 1:N ─ exposure_snapshots
           ├─ 1:N ─ conversations ─ 1:N ─ conversation_messages
           │                       └─ 1:N ─ conversation_summaries
           ├─ 1:N ─ memory_items / thesis_records ─ 1:N ─ thesis_assessments
           ├─ 1:N ─ pending_actions ─ 0:1 ─ executed_actions
           └─ 1:N ─ reports

market_events ─ 1:N ─ market_event_instruments ─ N:1 ─ instruments
market_events ─ 1:N ─ portfolio_event_relevance ─ N:1 ─ portfolio_snapshots
instruments (ETF) ─ 1:N ─ etf_holdings_snapshots
```

## Ograniczenia i indeksy

- `UNIQUE (telegram_user_id)`; unikalny symbol uwzględnia rynek/provider według uzgodnionej polityki.
- `CHECK (quantity > 0)` i kontrola dozwolonych typów transakcji.
- `CHECK (price > 0)` oraz walidacja kodu waluty w warstwie aplikacji lub przez referencyjną tabelę.
- Unikalny klucz idempotencji dla aktualizacji Telegrama oraz wykonania `pending_action_id`.
- Indeksy na kluczach obcych, `market_quotes(instrument_id, observed_at DESC)`, zadaniach po statusie i czasie oraz akcjach po `user_id/status`.
- `pending_actions.status`: `pending`, `approved`, `rejected`, `expired`, `failed`. Dozwolone przejścia muszą być wymuszone przez warstwę domenową.
- Wszystkie odczyty pamięci/raportów/tez filtrują właściciela, zakres i `expires_at`; relacja rozmowa–użytkownik musi być walidowana również przy zapisie.
- Indeksy `market_events(event_date, event_type)`, `portfolio_snapshots(user_id, as_of DESC)` oraz pamięci na `(user_id, conversation_id, expires_at)`.
- Deduplikacja wydarzeń według `(provider, external_id)` i reguł łączenia źródeł; podobny tytuł nie wystarcza.
- `UNIQUE (user_id, report_type, report_date)` dla jednego briefingu dziennie; retry dostarcza istniejący raport. Stany: `ready`, `partial`, `fallback`, `failed`; dostarczenie ma osobny stan.
- Tezy: `active`, `superseded`, `withdrawn`; oceny: `supports`, `weakens`, `unchanged`, `insufficient_data`. Ocena modelu nie nadpisuje historycznej tezy.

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
- Proponowane limity MVP: wiadomości do 7 dni (do kontekstu maks. 20), streszczenia do 30 dni, tezy/ustalenia do 90 dni, raporty do 30 dni. To ustawienia aplikacji do potwierdzenia, nie wdrożona polityka.
- Każdy rekord pamięci ma `expires_at`. Odczyt wyklucza wygasłe rekordy niezależnie od opóźnienia zadania czyszczącego; utworzenie streszczenia nie przedłuża automatycznie retencji danych źródłowych.
- `context_refs` to wersje/identyfikatory źródeł i parametry generacji, nie pełny prompt. Odtwarzanie kontekstu jest możliwe tylko w granicach jego retencji. Usunięcie pamięci obejmuje pochodne streszczenia, tezy, oceny, cache i raporty zawierające usuwaną treść.
- Zasady ograniczania kontekstu i usuwania opisuje [LLM_CONTEXT.md](LLM_CONTEXT.md); strukturę raportu [DAILY_BRIEF_CONTRACT.md](DAILY_BRIEF_CONTRACT.md).
- Kopie zapasowe PostgreSQL przechowuj poza Raspberry Pi, szyfruj i okresowo testuj odtworzenie.
- Kopie mają skończoną retencję; po odtworzeniu zastosuj rejestr usunięć przed udostępnieniem pamięci użytkownika.
- Nie przechowuj tokenów bota, kluczy API ani surowych danych uwierzytelniających w tabelach aplikacyjnych.
