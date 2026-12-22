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

### Wpływ FX i ekspozycja walutowa (dostępne)

| Metoda | Ścieżka | Zastosowanie |
|---|---|---|
| `GET` | `/portfolio/fx-impact` | Zmiana wartości PLN, efekt ceny i efekt FX |
| `GET` | `/portfolio/currency-exposure` | Wartość PLN i udział per waluta ekspozycji |
| `GET` | `/portfolio/results` | Wynik tygodniowy (20 tygodni ISO od poniedziałku): efekt ceny i FX per waluta |

Raporty są deterministyczne, bez LLM i bez dodatkowych snapshotów portfela.
Bazą raportów jest zawsze PLN. Ilość pochodzi z bieżącego portfela, bez
rekonstrukcji transakcji. Okno `period.from`–`period.to` to dwa ostatnie różne
**dni notowania** cen instrumentów obecnych w portfelu: `trading_date`, a przy
jego braku data UTC z `timestamp`. Czas pobrania (`fetched_at`) **nie** tworzy
granic okresu ani nie rozstrzyga wyboru notowań. Kursy FX nie tworzą
samodzielnie nowych granic okna. Ceny pozycji i kursy dobierane są jako ostatnie
dostępne **nie później niż** dzień granicy (as-of po dniu notowania).
Raport ekspozycji wymaga tylko ostatniej granicy (`period.from=null`,
`period.to` = dzień notowania). Telegram pokazuje samą datę `to`, bez „Okres”.
`total.value_start` to suma kosztów nabycia w PLN (`quantity × avg_purchase_price`
przeliczona kursem z dnia wyceny), a `total.total_change` to łączny wynik
portfela (`value − value_start`), bez dekompozycji walutowej i bez porównania
dziennego. Procent w Telegramie: `total_change / value_start`. Brak kursu do
przeliczenia kosztu którejś wycenionej pozycji → wynik niedostępny.
W `price_observations` i `fx_observations` `timestamp` nadal oznacza czas
notowania podany przez dostawcę, a `fetched_at` — czas pobrania rekordu
(przechowywany jako UTC naive), wyłącznie informacyjnie. Telegram i inne
powierzchnie użytkownika pokazują te czasy w Europe/Warsaw (CET/CEST).
Brak pomiarów daje `null` w okresie i jawne pozycje `unpriced`.

`GET /portfolio/results` przegląda ostatnie 20 tygodni ISO (poniedziałek–niedziela,
w tym bieżący) i zwraca tylko tygodnie z wyceną (bez danych — pomijane),
posortowane malejąco po `week_start`. Dla każdego tygodnia:
`week_label` (np. `W45`), `week_start`, `price_effect`, `fx_effect` (suma),
`fx_by_currency` (efekt FX per waluta ekspozycji), `total_change`, `status`.
Raport ma też `fx_currencies` — uporządkowaną listę walut kolumn (alfabetycznie,
bez PLN — FX w bazie jest zawsze 0). Dekompozycja jak w FX: porównanie niedzieli
końca tygodnia z niedzielą poprzednią, przy bieżących ilościach z portfela.
`notowanie` to najnowszy `fetched_at` pozycji portfela.

`POST /instruments` weryfikuje symbol przez skonfigurowane źródła cen. Telegram,
po potwierdzeniu kandydata z Google Search, używa `POST /instruments/manual`:
endpoint waliduje metadane i duplikaty, ale nie wymaga obsługi symbolu przez
providerów. Taka pozycja może pozostać `unpriced`, dopóki źródło cen nie zwróci
notowania.

`POST /instruments` i `PATCH /instruments/{symbol}` przyjmują opcjonalne
`nominal_currency` i `economic_currency` (trzyliterowe kody, np. USD i JPY).
Dotychczasowe `currency` pozostaje walutą kwotowania/legacy; brak nowych pól
oznacza użycie dotychczasowej waluty. Ustawienie nowego pola na `null` przywraca
dziedziczenie. Waluta zapisana przy cenie ma pierwszeństwo przy interpretacji
samej ceny — cena w USD nie jest traktowana jako cena w JPY.

Przykład instrumentu:

```json
{"symbol":"NIKKEI","name":"Nikkei exposure","asset_type":"ETF","currency":"USD","nominal_currency":"USD","economic_currency":"JPY"}
```

Najpierw wyceniamy w walucie ekonomicznej, następnie nominowanej; brak możliwości
wyceny daje `unpriced`. Jeśli cena jest w innej walucie, przeliczamy ją na walutę
wyceny przy użyciu kursów do PLN. To przypisanie ekspozycji, nie model hedgingu
ani look-through składu ETF. Dla ceny `P` w wybranej walucie i jej kursu `R` do PLN:

- wartość: `q * P * R`;
- efekt ceny: `q * (P1 - P0) * R0`;
- efekt FX: zmiana całkowita minus efekt ceny, równoważnie `q * P1 * (R1 - R0)`.

Składowe sumują się do zmiany całkowitej. Kwoty nie są zaokrąglane do groszy
w API (Telegram formatuje prezentację).

Obsługiwane są kursy bezpośrednie do PLN oraz wyłącznie cross przez EUR;
zapisana para odwrotna może zostać odwrócona (np. `EUR/GBP`).
**Nie ma ścieżki pośredniej przez USD.** USD/PLN jest dozwolone dla samej
ekspozycji USD lub przeliczenia ceny kwotowanej w USD.
Dodanie/edycja instrumentu rejestruje potrzebne pary FX w katalogu do kolejnych
odświeżeń cen. Raport również rejestruje brakujące wymagania. Sam endpoint
`GET /portfolio/fx-impact` nie odpytuje zewnętrznych providerów; komenda Telegram
`/fx` najpierw wywołuje odświeżenie cen, a dopiero potem ten raport. Po
rejestracji brakujących par standardowy refresh (ręczny, z `/fx` lub harmonogram)
uzupełnia dane. Niedostępność pary jest logowana przy refreshu i ujawniana przez
braki danych raportu.

Odpowiedź zawiera `positions`, `by_currency`, `total`, `period`,
`missing_fx_pairs`, `auto_added_fx_pairs` oraz `unpriced_reasons`.
Raport FX dodaje opcjonalną listę `daily_fx_rates` (domyślnie `[]`; dla ekspozycji
pusta). Obejmuje unikalne kursy walut ekonomicznych i nominowanych do PLN dla
instrumentów w portfelu lub watchliście, także legacy, oraz jawnie aktywne pary
FOREX. Sam wpis w katalogu nie oznacza aktywności. Kursy do PLN zachowują
reguły direct/inverse i cross przez EUR opisane powyżej.

Wiersz zawiera `pair`, `latest_rate`, `change_percent`, `latest_date`,
`previous_date` i `unavailable_reason`. Zmiana jest procentem
`(latest - previous) / previous * 100`, nie ułamkiem jak `share`.
Porównujemy ostatni dzień notowania danej pary z **poprzednim dniem kalendarzowym**,
nie dwa ostatnie pobrania ani okno `period` raportu wpływu. Używamy `trading_date`
(dla legacy daty UTC z `timestamp`); obie nogi cross muszą pochodzić z tego samego
dnia. Nie zastępujemy brakującego dnia wcześniejszą sesją. Brak lub niedodatni
kurs daje `null`, nie 0%: `missing_latest` oznacza brak ostatniego kursu,
`missing_previous` — brak prawidłowego mianownika z poprzedniego dnia.
`previous_date` wskazuje dzień wymagany do porównania, nawet gdy danych brakuje;
przy `missing_latest` obie daty są `null`. Kursy i procenty zachowują Decimal.
`daily_fx_rates` pozostaje informacją o zmianie dziennej, niezależnej od okresu
wpływu. Raport dodaje również `period_fx_rates` (dla ekspozycji `[]`): wiersze
`pair`, `start_rate`, `end_rate`, `change_percent`. Kursy są dobierane as-of na
granicach `period`, dokładnie jak przy wycenie pozycji, z tymi samymi regułami
direct/inverse/cross EUR. Zmiana to `(end_rate - start_rate) / start_rate * 100`;
brak granicy lub kursu daje `null`, nie 0%. Decimal zachowuje pełną precyzję.
Telegram pokazuje kursy „od” i „do” oraz zmianę **w okresie raportu**, między
„Suma:” a tabelą wpływu. Starsze payloady bez `period_fx_rates` nadal korzystają
z sekcji dziennej. Przykład: w poniedziałek przed publikacją nowej tabeli NBP
oba końce okresu piątek–poniedziałek mogą używać tego samego kursu piątkowego.
Wtedy zerowy wpływ FX jest prawidłowy, nawet jeśli dzienna zmiana kursu piątek
względem czwartku była niezerowa.

### Równoległa księga portfela v2 (eksperymentalna)

Nowe endpointy `/portfolio-ledger/*` używają tabeli `portfolio_ledger_events`
i nie zmieniają ani nie zasilają automatycznie starego `/portfolio` oraz
`/transactions`. To pierwszy etap migracji — przed przełączeniem trzeba
zaimportować i uzgodnić historię.

| Metoda | Ścieżka | Zastosowanie |
|---|---|---|
| `POST` | `/portfolio-ledger/events` | Dopisanie BUY, SELL lub DIVIDEND |
| `GET` | `/portfolio-ledger/events` | Historia (opcjonalny filtr `symbol`) |
| `GET` | `/portfolio-ledger/summary` | Projekcja historii FIFO w walucie `BASE_CURRENCY` (domyślnie PLN) |
| `GET` | `/portfolio-ledger/results` | Tygodniowy efekt ceny i FX dla dodatnich ilości ledgera |
| `GET` | `/portfolio-ledger/performance` | Raport 365 dni i roczne wyniki/XIRR/podatek |
| `POST` | `/portfolio-ledger/annual-taxes` | Zapis ręcznie ustalonego podatku za zakończony rok |
| `GET` | `/portfolio-ledger/annual-taxes` | Lista zapisanych podatków rocznych |
| `POST` | `/portfolio-ledger/xtb-import/preview` | Walidacja partii XTB i podgląd nowych zdarzeń bez zapisu |
| `POST` | `/portfolio-ledger/xtb-import` | Atomowy zapis partii XTB z ponowną kontrolą duplikatów |

Prywatny bot Telegram przyjmuje pliki XLSX `IKE_…` i `PLN_…` do 20 MB jako
dokumenty, pokazuje podgląd i wymaga zatwierdzenia przed zapisem. Importer
czyta `Cash Operations`, obsługuje BUY/SELL/dywidendy, a pozostałe przepływy
pomija. Powtórne importy pomija po identyfikatorach operacji XTB; dodatkowo
transakcje ręczne dopasowuje po typie, symbolu, brokerze, rachunku, dacie,
ilości i cenie. Kwota operacji dywidendy jest wypłatą netto w PLN; importer
dodaje osobno wykazane potrącenie do brutto, zapisuje podatek oddzielnie
i zachowuje wartość netto, lecz nie odtwarza oryginalnej waluty ani FX
dywidendy.

`/portfolio-ledger/results` zwraca ten sam format co `/portfolio/results`:
ostatnie 20 tygodni ISO, efekt ceny (`price_effect`), efekt FX (`fx_by_currency`,
`fx_effect`) i sumę (`total_change`). Ilości są odtwarzane z BUY/SELL na
początku tygodnia, a wycena jest dzielona na odcinki pomiędzy granicami tygodnia
i rzeczywistymi transakcjami. Zmiana ilości przy BUY/SELL jest przepływem
kapitału, nie zyskiem; raport liczy tylko zmianę ceny/FX podczas posiadania
jednostek, w tym do momentu sprzedaży. Dywidendy i opłaty nie są częścią
wyniku C/FX/T. Dodatkowe `active_portfolio_total.dividends_net_base` to suma
historycznych dywidend netto pozycji z dodatnią ilością na dzień raportu,
osobno według symbolu, brokera i typu rachunku. Obejmuje całą zapisaną
historię aktywnej pozycji, także po częściowej sprzedaży, bez ograniczenia
do 20 tygodni; pomija zamknięte pozycje i przyszłe zdarzenia. Wykorzystuje
historyczny FX dywidendy, odejmuje zapisany podatek oraz prowizje/opłaty
według ich własnych kursów FX. Brak bieżącej ceny nie blokuje tej sumy.
To netto według zapisów ledgera, nie potwierdzenie potrąceń z wyciągu bankowego.
Telegram pokazuje `DIV` pod `TOTAL`, `netto` w kolumnie Start i kwotę
wyrównaną do końca T; wolne miejsce C/FX służy wyłącznie do zmieszczenia kwoty
bez poszerzania tabeli. Kwoty niemieszczące się w wolnym miejscu używają notacji naukowej.
Nie jest to wyliczenie PIT. Stary
`/portfolio/results` nadal korzysta wyłącznie ze starego `/portfolio`.

`GET /portfolio-ledger/performance` zwraca okres ruchomych 365 dni oraz lata
kalendarzowe (bieżący jako YTD), najnowsze pierwsze. Raport nie wymaga osobnych
wpisów wpłat/wypłat ani salda gotówki. BUY jest ujemnym przepływem, SELL
dodatnim, dywidenda dodatnim wpływem netto po podatku i opłatach. Niesprzedane
pozycje są wyceniane na koniec okresu jako końcowy przepływ. W tabeli rocznej
BUY pokazuje wartość zakupów, SELL — wpływy ze sprzedaży; wynik uwzględnia też
dywidendy, prowizje i zmianę wyceny. Brak ceny lub FX oznacza jawną
niekompletność oraz brak wyniku/XIRR zamiast pozornie dokładnego wyniku.
Roczny podatek należny jest szacowany jako 19% dodatniego zrealizowanego wyniku
FIFO po kosztach; dywidendy nie wchodzą do tego obliczenia. Zapisany
`annual-taxes.amount` jest pokazywany jako podatek zapłacony. Kalkulacja nie
uwzględnia przenoszenia strat między latami.

Każdy nowy wpis wymaga `broker` (nazwa, np. XTB lub BOS) i `account_type`:
`STANDARD` (zwykły rachunek) albo `IKE`. Broker jest normalizowany do wielkich
liter i bez skrajnych spacji; stosuj jedną nazwę konsekwentnie. Można używać
wielu brokerów, również zwykłego rachunku i IKE u tego samego brokera.
FIFO i wyniki są oddzielne dla `(symbol, broker, account_type)`. Sprzedaż
nie korzysta z jednostek u innego brokera ani na innym typie rachunku.
Summary i historia zwracają oba pola. GET `/events` przyjmuje filtry
`symbol`, `broker`, `account_type`; GET `/summary`: `broker`, `account_type`.

```json
{"event_type":"BUY","symbol":"PKO","broker":"BOS","account_type":"IKE","quantity":"0.1234","unit_price":"30.1234","currency":"PLN","occurred_at":"2024-01-03T10:00:00+01:00"}
```

BUY/SELL wymagają `quantity` i `unit_price`; DIVIDEND przyjmuje albo
`net_amount`, albo parę `gross_amount`/`tax_amount`. Każde zdarzenie przyjmuje kod
`currency` i opcjonalny `fx_rate_to_base`; dla waluty innej niż bazowa kurs jest
wymagany. Kurs zapisuje się przy zdarzeniu, więc późniejsze zmiany źródeł kursów
nie zmieniają historycznego wyniku. Kwoty i ceny są w walucie zdarzenia.

Koszty są rozdzielone:

- `commission_amount`, `commission_currency`, `commission_fx_rate_to_base`:
  prowizja brokera (domyślnie waluta zdarzenia);
- `fx_fee_amount`, `fx_fee_currency`, `fx_fee_rate_to_base`: jawna opłata
  przewalutowania; przy dodatniej kwocie waluta jest wymagana.

Kurs kosztu wynosi 1 w walucie bazowej, dziedziczy kurs zdarzenia dla tej samej
waluty lub wymaga jawnego podania dla innej waluty. Spread zawarty w kursie
transakcji nie jest automatycznie doliczany jako opłata. Dawne `fee_amount`
nie jest przyjmowane przez nowe API/CSV; w DB kolumna zachowuje wcześniejsze
wartości i odpowiada teraz prowizji.

Polska dywidenda w PLN: `net_amount` to wypłata po potrąceniu podatku, przed
ewentualnymi osobno zapisanymi opłatami. Domyślna stawka wynosi 0.19 na
`STANDARD`, a 0 na `IKE`; system
liczy `brutto = netto / (1 - stawka)`, zaokrągla brutto do groszy HALF_UP,
a podatek stanowi różnicę brutto-netto. Odpowiedź zawiera `net_amount`,
`gross_amount`, `tax_amount`, `withholding_rate` oraz
`tax_source="estimated_from_net"`. To rekonstrukcja, nie gwarancja zgodności
z zaokrągleniami brokera. Gdy masz dokładne dane wyciągu, podaj brutto i podatek:
`tax_source="reported"`. Dla netto w walucie obcej wymagane jest jawne
`withholding_rate` (np. 0.15); stawka 19% nie jest stosowana automatycznie.
Netto i brutto/podatek nie mogą być jednocześnie wejściem.

```json
{"event_type":"DIVIDEND","symbol":"PKO","broker":"BOS","account_type":"STANDARD","net_amount":"81.00","currency":"PLN","occurred_at":"2024-08-08T12:00:00+02:00"}
```

Summary odtwarza ilość i pozostały koszt nabycia FIFO, realizowany wynik netto
kosztów sprzedaży oraz dywidendę netto pomniejszoną o osobne opłaty.
`commissions_base` i `fx_fees_base` pokazują koszty oddzielnie; `fees_base`
pozostaje ich sumą, już uwzględnioną w wynikach (nie odejmuj jej ponownie).
Koszt zakupu uwzględnia obie opłaty. BUY/SELL nie mają pola `tax_amount`
w żądaniu ani odpowiedzi (nawet jawne 0 jest odrzucane):
nie naliczamy podatku rocznego per transakcja, a wynik nie jest wyliczeniem PIT.
Starsze wpisy z podatkiem transakcyjnym zachowują wcześniejsze wyliczenie.
Sprzedaż przekraczająca ilość odtworzoną z księgi zwraca
`409`; wpisy są append-only (korekta wymaga osobnego zdarzenia korekcyjnego,
które nie jest jeszcze zaimplementowane). Księga zaczyna się od pierwszego
zakupu; nie ma salda otwarcia. Ilość może mieć do 8 miejsc po przecinku,
cena jednostkowa do 4; nadmiarowe istotne cyfry są odrzucane, nie obcinane.
Dokupywanie i częściowe sprzedaże rozliczają kolejne partie FIFO.

### Initial load CSV

Szablon z fikcyjnymi danymi: [portfolio-ledger-init.csv](examples/portfolio-ledger-init.csv).
Zastąp wszystkie przykładowe wiersze własną pełną historią. Format: CSV UTF-8,
separator przecinek, kropka dziesiętna, daty ISO 8601 z offsetem (zalecane);
puste opcjonalne komórki oznaczają brak pola. `quantity`/`unit_price` są puste
dla dywidendy, pola brutto/netto dla BUY/SELL. BUY/SELL: komórka `tax_amount`
musi być pusta; rocznego podatku nie wpisuj do każdej sprzedaży. Szablon zawiera dywidendę
wprowadzoną netto. Dla wyciągu z brutto i podatkiem pozostaw `net_amount` oraz
`withholding_rate` puste. API i import korzystają z tej samej walidacji i
rekonstrukcji podatku. Dostosuj prowizję i koszt przewalutowania do walut
rzeczywiście pobranych przez brokera, nie doliczaj spreadu po raz drugi.

Na laptopie, w repo na branchu z ledgerem, po instalacji zależności:

```bash
# Terminal 1: tunel SSH; dopasuj użytkownika, host oraz lokalny port.
ssh -N -L 15432:127.0.0.1:5432 user@database-host
# Terminal 2: ustaw DATABASE_URL w lokalnym, ignorowanym .env,
# kierując połączenie na 127.0.0.1:15432, do właściwej bazy.
python -m scripts.import_portfolio_ledger moja-historia.csv
python -m scripts.import_portfolio_ledger moja-historia.csv --commit
```

Nowa tabela musi już istnieć i mieć aktualne kolumny kosztów
(utworzone/uzupełnione przez `init_db()` podczas wdrożenia);
import nie uruchamia migracji. Przed zapisem wykonaj kopię bazy. Domyślny
dry-run waliduje i wycofuje transakcję, `--commit` zapisuje wszystko atomowo.
Import wymaga pustej księgi, więc powtórne uruchomienie po zapisie nie dubluje
historii. Wiersze są sortowane po czasie; przy identycznym czasie zachowują
kolejność z CSV. Błąd wiersza wskazuje numer linii, brakujące FX albo historyczne
oversell przerywają import. Stare `portfolios` i `transactions` nie są zmieniane.

Codzienny refresh śledzi pozycje ledgera z ilością > 0, a dla symboli jeszcze
nieprowadzonych w ledgerze dodatnie ilości starego portfela. Sprzedaż częściowa
nie wyłącza cen; całkowita wyłącza, ponowny zakup włącza. Watchlista i jawnie
śledzone instrumenty FOREX pozostają niezależnymi powodami pobierania cen.
Historyczne notowania sprzedanych papierów nie są kasowane. Jawne żądanie
odświeżenia konkretnego symbolu nadal działa.

### Podatek roczny

Podatek za rok zapisuje się osobno, nie jako BUY/SELL ani jako potrącenie
dywidendy. Kwota `amount` jest w PLN, nieujemna (0 jest dozwolone).
`tax_year` musi być zakończonym rokiem; powtórny zapis tego samego roku zwraca
409. Endpoint zapisuje ręcznie ustaloną kwotę rozliczenia, nie oblicza PIT
ani nie oznacza daty faktycznej zapłaty. Nie zmienia FIFO, ilości aktywów ani
wyniku pozycji w `/summary`; roczne kwoty odczytuje się osobnym GET.

```http
POST /portfolio-ledger/annual-taxes
Content-Type: application/json

{"tax_year":2024,"amount":"38.00","notes":"Rozliczenie PIT za 2024"}
```

Kontrakty wejścia BUY/SELL i DIVIDEND są osobnymi wariantami OpenAPI,
wybieranymi przez `event_type`. Import CSV stosuje te same warianty:
kolumna podatku służy wyłącznie dywidendom. Annual tax nie jest częścią
initial load transakcji; wprowadź go osobnym endpointem. Rejestr podatku rocznego pozostaje ogólny,
nie jest przypisany brokerowi ani IKE i nie nalicza automatycznie podatku IKE.

Pozycja zawiera `status`, wybraną `currency`, `fallback_used`,
`price_observations` i `fx_observations` (rzeczywiste daty, źródła, ceny).
Przy fallbacku zachowane są także powody nieudanej wyceny ekonomicznej.
`missing_fx_pairs` obejmuje niezrealizowane wymagania także wtedy, gdy fallback
nominowany się powiódł; nie obejmuje niepotrzebnej pary direct, jeśli cross działa.
Agregaty pomijają `unpriced`; nie są pełną wyceną portfela przy brakach danych.
Udział `share` jest ułamkiem wartości wycenionej części portfela, nie procentem.
`auto_added_fx_pairs` wskazuje tylko pary zarejestrowane w danym żądaniu.
Dane starsze niż granica nie są automatycznie odrzucane; ich wiek jest jawny
w obserwacjach. Nie zakładamy zsynchronizowanych snapshotów od różnych dostawców.

Telegram rozpoznaje m.in. „podaj mi wpływ fx” i „daj mi raport ekspozycji na
waluty”, bez zapytania do modelu AI.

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
