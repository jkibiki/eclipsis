# MVP Status

Ostatnia aktualizacja: 2026-12-22.

- 2026-12-22: test na dwóch nowych eksportach XTB z okresu
  2026-10-28–2026-11-28: PLN zawiera wyłącznie wpłatę/odsetki (0 zdarzeń do
  importu, 5 pominiętych operacji), IKE zawiera 23 BUY/SELL i 4 pominięte
  operacje. Wszystkie 23 identyfikatory IKE istnieją już w bazowym CSV.
  Symulacja na izolowanym SQLite z 403 wpisami: preview oraz commit zwróciły
  0 nowych i 23 duplikaty; liczba wpisów nie zmieniła się. Produkcyjna baza
  nie była modyfikowana. Testy importu/Telegrama: 160 passed. Pełny zestaw
  Windows: test backupu nie zbiera się z powodu `fcntl`; po jego pominięciu
  1673 passed, 11 znanych faili środowiskowych POSIX/Windows (CI shell,
  nazwa pliku z newline, ścieżka w Telegram preview). Test na Pi i wdrożenie
  wykonano na tymczasowym worktree bazującym na `aa526717`: testy XTB/Telegram
  160 passed, pełny zestaw z pominięciem testu backupu 1684 passed. `openpyxl`
  do testu Pi zainstalowano tylko pod `/tmp`; aktywna `.venv`, checkout, usługa
  i baza nie były modyfikowane. Wdrożenie i test załączników przez Telegram
  pozostają do wykonania.

- 2026-12-09: dodano przyrostowy import plików XTB `IKE_…xlsx` i `PLN_…xlsx`
  przez prywatny Telegram, z podglądem, wymaganym zatwierdzeniem, atomowym
  zapisem oraz pomijaniem wcześniej zaimportowanych i ręcznie wpisanych
  transakcji. Obsługiwane są BUY/SELL/dywidendy; pozostałe przepływy gotówkowe
  są pomijane. Eksport XTB rozdziela wypłatę dywidendy netto i potrącenie,
  dlatego brutto jest rekonstruowane jako ich suma w PLN; zachowany jest wpływ
  netto, ale bez oryginalnej waluty/FX dywidendy. Weryfikacja czterech
  lokalnych eksportów oraz 11 dopasowanych dywidend z historycznym CSV
  potwierdziła mapowanie i rekonstrukcję kwot. Lokalnie:
  `python -m pytest tests/test_xtb_import.py tests/test_telegram_bot.py -q`
  — 160 passed; `git diff --check` bez błędów. Bez pełnej regresji, walidacji
  na Raspberry Pi ani wdrożenia.

- 2026-11-28: normalizacja odpowiedzi NLP przed ścisłą walidacją akceptuje
  różny casing, aliasy pól, liczby z przecinkiem, waluty/rachunki bez
  rozróżniania wielkości liter i pełne daty `DD.MM.YYYY`; krótki rok wymaga
  doprecyzowania. Jawny kurs FX jest widoczny w podsumowaniu i trafia do
  ledgera dopiero po zatwierdzeniu przez użytkownika. Diagnostyka odrzucenia
  planu zapisuje ścieżki pól bez wartości ani pełnej odpowiedzi modelu.
  Lokalnie: `python -m pytest tests/test_telegram_actions.py
  tests/test_telegram_bot.py tests/test_price_integration.py -q` — 401 passed.
  Pełny zestaw lokalny jest ograniczony przez Windows: test backupu nie zbiera
  się z powodu braku `fcntl`, a bez niego 11 testów CI/deploy/preview zależnych
  od POSIX-owego shella lub nazw plików zawodzi. Dokładny diff w tymczasowym
  worktree na Pi z produkcyjnego `54de69d`: `.venv/bin/python -m pytest
  --ignore=tests/test_database_backup.py -q` — 1677 passed; worktree usunięty.
  Push i automatyczny deploy `44fdbcb` potwierdzone wpisem `SUCCESS deployed`
  (GitHub Actions run `46147666396`); SHA checkoutu zgodny, bot `active`,
  `/health` i `/db-check` HTTP 200. Nie testowano Gemini ani Telegram live.

- 2026-11-15: `/results_ledger` pokazuje pod `TOTAL` jeden wiersz `DIV`,
  z `netto` w kolumnie Start i sumą PLN wyrównaną do końca T, bez
  poszerzania tabeli. Suma obejmuje zapisane historyczne dywidendy pozycji
  nadal aktywnych według symbolu, brokera i rachunku, po podatkach i opłatach
  z ledgera; zamknięte pozycje i przyszłe zdarzenia są pomijane. C/FX/T
  pozostaje bez zmian. Netto jest dostępne także przy braku bieżącej ceny.
  Walidacja lokalna: `python -m pytest tests/test_fx_reports.py
  tests/test_telegram_fx.py tests/test_portfolio_ledger.py
  tests/test_telegram_bot.py tests/test_briefing_contracts.py -q` — 345 passed.
  Dokładny diff na Pi w tymczasowym worktree z produkcyjnego `3d5aec3`:
  `.venv/bin/python -m pytest --ignore=tests/test_database_backup.py -q`
  — 1659 passed (SQLite); worktree usunięty. Pylance: bez błędów składni
  zmienionych usług i bez diagnostyk w czterech zmienionych plikach Python.
  Nie testowano backupu, PostgreSQL ani wysyłki live Telegram.
  Push i automatyczny deploy `2a4a3b8` potwierdzone wpisem `SUCCESS deployed`
  (GitHub Actions run `43700713223`); SHA checkoutu zgodny, bot `active`,
  `/health` i `/db-check` HTTP 200. Live `/portfolio-ledger/results` HTTP 200:
  suma DIV zgodna z netto aktywnych pozycji `/portfolio-ledger/summary`,
  wiersz bezpośrednio pod TOTAL, identyczna szerokość i pozostałe linie
  raportu bez zmian. Bez wysyłania wiadomości Telegram. Nieznane pliki
  i prywatna konfiguracja Pi zachowane.

- 2026-11-13: lokalna zmiana routingu cen: symbole GPW `PKO`, `PKOBP`, `PZU`
  oraz warianty `.WA` są jawnie mapowane do Twelve Data z MIC `XWAR`, potem do
  właściwego listingu Yahoo; nie odpytują Stooq. Odświeżanie zachowuje
  oryginalny symbol w `price_history`. Przy bieżącym FX pierwsza próba idzie do Twelve
  Data, a NBP jest fallbackiem; dla jawnej daty historycznej zachowano
  kolejność NBP → Twelve Data. Raport Telegram `/portfolio` nie wyświetla już
  kolumny rachunku. Testy mockowane: zestaw provider/refresh/integracja cen —
  253 passed; `tests/test_telegram_bot.py` — 152 passed. Brak live quote i
  potwierdzenia planu/symboli Twelve Data. Pi poza siecią (`gothampi.local`
  nierozwiązywalny), bez commit/deploy; zmiany pozostają lokalne.

- 2026-11-10: lokalna poprawka `/daily` i `/weekly`: jawne aliasy symboli
  portfolio/watchlisty wskazuja na istniejace kanoniczne wpisy katalogu bez
  przepisywania historii ledgera (m.in. `100D.UK` -> `100D.L` i
  `ETFBDIVPL.PL` -> `ETFBDIVPL.WA`). Testy briefingu: 96 passed; brak
  wdrozenia na Pi, wiec produkcyjny bot nadal wymaga tej poprawki.

- 2026-11-10: poprawiono ręczne briefingi LLM. `/daily` obejmuje wczoraj
  od lokalnej północy oraz dziś do `as_of`, rozdzielając ustalenia obu dni.
  Dodano ręczne `/weekly`: bieżący tydzień ISO do chwili uruchomienia plus
  research potwierdzonych/niepewnych wydarzeń kolejnego tygodnia, m.in. wyników
  i earnings calls. Dla ETF język wybiera ISIN: prefiks `PL` -> polski research;
  inny/brak ISIN -> research angielski i synteza polska; pozostałe instrumenty
  używają polskiego promptu. Brak schedulera, retry i dodatkowego tłumacza.
  Deploy korekty zakresu `66c8d7e` SUCCESS; Pi: bot active, `/health` i
  `/db-check` HTTP 200.
  Dokładny diff przetestowany na Pi: briefing + Telegram 240 passed. Bez live
  Gemini/Telegram, więc jakość rzeczywistej odpowiedzi nie była oceniana.
- 2026-11-10: uruchomiono backup PostgreSQL do `eclipsis-onedrive:EclipsisBackup`
  bez warstwy `rclone crypt`. Naprawiono weryfikację uploadu i domyślny remote;
  wdrożone na Pi (`58d0ea7`). Ręczny zrzut
  `eclipsis-backup-2026-11-10_163719.sql.gz` oraz wcześniej oczekujący backup
  z 2026-11-09 znajdują się w OneDrive; lokalne pliki backupu po weryfikacji
  usunięto z bufora. `RCLONE_REMOTE` ustawiono jawnie, `.env` ma tryb 0600.
  Zainstalowano jeden cron `03:00 UTC`; tygodniowa/miesięczna retencja korzysta
  z tych samych zrzutów. Błędy trafiają do systemowego `logger`; brak lokalnego
  mailera. Testy backupu na Pi: 15 passed; `/health` i `/db-check` HTTP 200,
  bot aktywny. Miesięcznej próby odtworzenia jeszcze nie wykonano.
- 2026-11-10: migracja ścieżek runtime Telegram/daily/refresh na ledger.
  `/portfolio`, FX, exposure, weekly-ledger i performance bazują na
  `portfolio_ledger_events`; `/results` usunięto z Telegrama, „wyniki” kierują
  do `/results-ledger`. BUY/SELL są append-only i potwierdzane; broker/rachunek
  jest wymagany, chyba że jest jednoznaczny z aktywnej pozycji. Zmiana ilości
  staje się BUY/SELL różnicy, a zdjęcie pozycji wymaga ceny SELL. Testy
  przekrojowe Telegram/actions/aliases/prices/performance/FX/daily: 843 passed.
  Pełny run Windows wcześniej miał 11 środowiskowych faili w testach CI/deploy/preview
  (newline w ścieżce i POSIX shell fixtures); zmienione moduły są zielone. Nie commitowano
  ani nie wdrażano; legacy backend routes/model pozostają dla kompatybilności.
- 2026-11-10: menu Telegram zawężono do `/quota`, `/portfolio`, `/fx`,
  `/exposure`, `/results_ledger`, `/results_365`, `/results_yearly`, `/daily`
  i `/refresh_prices`. Pozostałe komendy nadal są obsługiwane po wpisaniu
  ręcznie. Testy menu/startup: 3 passed. Lokalnie, bez deployu.
- 2026-11-10: `/results-ledger` ma wiersz `TOTAL` przed tygodniami, z C/FX/T
  aktywnych FIFO lotów od najwcześniejszego nadal otwartego nabycia. To lifetime
  dekompozycja, nie suma 20 tygodni; niepełna wycena pokazuje kreski i listę
  braków. Test 10-letniej pozycji USD: C 2000, FX 1500, T 3500 PLN, także przy
  pustej tabeli tygodniowej.

- 2026-11-10: odtworzono i zapisano 42 dywidendy MBANK STANDARD dla 12
  instrumentów na podstawie historii transakcji, ilości na dzień prawa i
  harmonogramów wypłat emitentów. Suma brutto: 12825,77 PLN; podatek 19%:
  2436,87 PLN. To rekonstrukcja uprawnień i estymacja podatku, a nie
  potwierdzenie kwot netto ani faktycznych potrąceń z wyciągu gotówkowego
  mBanku. Ponowny dry-run rozpoznał 42/42 jako już zaimportowane. Po zapisie
  `/health`, `/db-check` i `/portfolio-ledger/performance` zwróciły HTTP 200;
  okresy performance kompletne, bez braków cen/FX, bot aktywny. Usunięto
  stagingowy skrypt z hosta i kontenera; backup sprzed importu zachowano.

- 2026-11-10: zaimportowano 260 transakcji mBank STANDARD i SELL 20 ETFW20L;
  razem 261 zdarzeń. Prowizje eksportowe: 3674,45 PLN. Pierwszą estymatę
  umorzenia 55,10 EUR zastąpiono proxy WIG20 TR: zamknięcie 3707,17 (2015-07-02)
  do 3749,86 (2021-05-05), +1,1516%; SELL 20 po 264,5113 PLN, brutto 5290,23.
  Uzupełniono siedem benchmarkowych cen granicznych `ETFW20L` za 2015–2020
  i dzień umorzenia. Źródło poziomów: archiwum BiznesRadar WIG20TR; wartości
  są estymatą benchmarkową, nie faktycznym NAV/rozliczeniem funduszu.
  Zaimportowano 3330 dziennych cen Yahoo dla MODIVO/CCC (`MDV.WA`), zakres
  2013-10-17–2026-11-09. WIG20 TR nie ma dostępnych świec z Yahoo/Stooq;
  zastosowano wyłącznie jawne ceny graniczne dla otwartego ETFW20L.
  PZU: 11 transakcji sprzed splitu skorygowano ilością ×10 i ceną ÷10,
  bez zmiany nominału transakcji ani prowizji. Transfer 136 akcji MBANK→BOSSA
  ujęto parą SELL/BUY po FIFO 50,6043 PLN/szt., z opłatą 50 PLN na SELL;
  data 2026-10-02 jest oznaczona jako szacowana. Dodano zakup 8 PZU z
  `hisPW.csv` (69,78 PLN, prowizja 5 PLN). Pozycje: MBANK 0, BOSSA 144,
  koszt bazowy 7445,42 PLN.
  Przed zapisami backup PostgreSQL zweryfikowano `pg_restore` 16; staging
  usunięty. Performance API: rolling 365 dni i lata 2013–2026 kompletne,
  `missing_prices_or_fx` puste. Testy: 58 passed. `/health` i `/db-check`
  HTTP 200, bot aktywny. Bez deployu/commita.

- 2026-11-09: po diagnozie pustego XIRR uzupełniono brakujące historyczne
  notowania graniczne i kursy FX w produkcyjnej `price_history`. Backup
  PostgreSQL zweryfikowano zgodnym `pg_restore` 17 przed zapisem. Rzeczywisty
  endpoint `/portfolio-ledger/performance` zwrócił `complete=true`, niepusty
  XIRR i pustą listę braków dla rolling 365 dni oraz lat 2024–2026 YTD; oba
  formaty Telegrama poprawnie wyświetlają XIRR. Lokalny test modułu:
  `python -m pytest tests/test_portfolio_performance.py -q` — 5 passed.
  Bez pełnej regresji. Poprawka diagnostyczna wyświetlania brakujących symboli
  pozostaje lokalna, niecommitowana i niewdrożona.

- 2026-11-09: korekta `/portfolio-ledger/performance`: nie wymaga osobnych
  wpłat/wypłat ani salda gotówki. BUY jest ujemnym przepływem XIRR, SELL
  dodatnim, dywidenda dodatnim wpływem netto; końcowa wartość obejmuje tylko
  wycenione otwarte pozycje. Roczny szacunek to 19% dodatniego zrealizowanego
  wyniku FIFO po kosztach, bez dywidend i przenoszenia strat. Raport zachowuje
  jawny status przy brakujących cenach/FX.

- 2026-11-09: lokalny endpoint `GET /portfolio-ledger/results` i Telegram
  `/results-ledger` wraz z aliasami „wyniki ledgera” i „wyniki inwestycji
  z ledgera”. Tygodniowy raport w formacie `/results` segmentuje wycenę
  na granicach tygodnia i rzeczywistych BUY/SELL, licząc efekt ceny/FX podczas
  posiadania jednostek; kapitał transakcji jest neutralnym przepływem. Pomija
  dywidendy i opłaty. Pierwsza wersja (tylko bieżące ilości na obu granicach)
  była błędna przy transakcjach śródtygodniowych. Korekta: Pi — testy FX/ledger
  80 passed, pełna regresja 1566 passed; CI full Python 3.11/3.12 i deploy
  `742bc04` zakończone sukcesem. Pi: Telegram active, `/health`, `/db-check`
  i `/portfolio-ledger/results` OK. Read-only porównanie po wdrożeniu wykazało
  różnice we wszystkich 6 wspólnych tygodniach.

- 2026-11-09: tygodniowy backfill ledgerowych cen/FX: daily korzysta już z
  `tracked_symbols()` i nie odpytuje zamkniętych pozycji ledgerowych. Dodano
  `--weekly-ledger [WEEKS]` oraz bezsieciowy `--dry-run`; bierze otwarte pozycje
  i symbole z transakcjami w oknie, pobiera piątkowe granice i omija ceny już
  obecne w tygodniu. XTB suffixy są mapowane na Yahoo (`.FR/.UK/.PL/.US`), a
  `X7PS.DE` na alternatywne notowanie `X7PS.MI` po zgodnej nazwie produktu.
  Próbka Yahoo 22/22 symboli dała cenę za 2026-11-06. Produkcyjny dry-run:
  20 piątków, 22 aktywa, 4 pary FX, początkowo 447 brakujących slotów. Po
  backupie PostgreSQL (`pg_restore --list` OK, dump lokalny 0600; brak
  skonfigurowanego `eclipsis-crypt`, więc bez wysyłki do chmury) wykonano
  backfill bez Twelve Data: 464 quote rows, 1 failure. Końcowy dry-run wskazał
  tylko `SPCX.US` / 2026-07-03; Yahoo nie ma tego XTB CFD, więc bez zgadywania
  ceny pozostaje jawna luka. Windows testy cen/ledgera 297 passed, Pi pełna
  regresja 1574 passed. Daily nadal wybiera otwarte ledgerowe ilości.

- 2026-11-06: regresja live roboczego resolvera daily na Pi, izolowany
  worktree na `c62fb9f`, rzeczywista lista 14 pozycji portfela i 1 watchlisty.
  Po załadowaniu produkcyjnego `.env` do procesu testowego: 9/9 przypadków
  poprawnych. Dokładny ticker i pełna nazwa bez LLM (0,035–0,037 s).
  Rozgrzana Ollama `qwen2.5:1.5b`: `stooxx banks` 4,502 s, powtórnie
  3,581 s; `stoxx banks` 3,914 s; `europejskie banki` 5,543 s; `banks`
  4,014 s — wszystkie wskazały `X7PS.MI`. Nieznana nazwa: timeout lokalny
  60,165 s, rzeczywisty Gemini zwrócił null w 1,034 s; poprawne doprecyzowanie.
  Wymuszony rzeczywisty lokalny timeout w osobnym adapterze (limit 0,001 s):
  Gemini wskazał `X7PS.MI` w 0,714 s; końcowa komenda w 0,920 s.
  Pierwszy przebieg na zimnym modelu przekraczał 60 s; listowy prompt miał
  około 512 tokenów, a Ollama kontynuowała przetwarzanie po timeoutcie klienta.
  Fallback tego pierwszego przebiegu nie był miarodajny: brak załadowania
  `.env` w testowym worktree, nie brak klucza w produkcyjnej konfiguracji.
  Zestaw nie jest benchmarkiem ogólnej trafności ani dowodem niskiej latencji
  zimnego startu. Testowano wybór tickera i końcową komendę, nie generowanie
  briefingu/research. Stan pozycji i watchlisty przed/po identyczny; bez
  wysyłki Telegram i bez wykonanych briefingów. Worktree usunięty;
  bez wdrożenia, zmian kodu runtime, konfiguracji ani restartu bota.

- 2026-11-06: robocza obsługa `daily <nazwa>`: dokładne dopasowania bez LLM,
  pozostałe frazy przez Ollamę z listą nazw i tickerów portfela/watchlisty,
  fallback Gemini bez Search. Usunięte dopasowanie słów i `SequenceMatcher`.
  Python akceptuje wyłącznie ticker z przekazanej listy; bez progu confidence
  i potwierdzenia dla daily. Brak poprawnej odpowiedzi obu modeli zatrzymuje
  briefing. Audyt modelowego wyboru zapisuje etap `instrument_resolution`.
  Windows: routing/bot/aliasy 495 passed; po uzupełnieniu testów daily
  38 passed, cały moduł akcji 200 passed. Pi: dokładny diff czterech plików
  w tymczasowym worktree na produkcyjnym `c62fb9f`, testy akcji, bota,
  aliasów, manualnego briefingu i kontraktów — 597 passed (41,74 s).
  Worktree usunięty. Kontrola sygnatur: 11 zgodnych wywołań; diagnostyka czysta.
  Bez pełnej regresji, live LLM, testowej wysyłki Telegram ani zmian portfela.
  Zmiana nie jest wdrożona; aktywny bot na Pi pozostał na `c62fb9f`.

- 2026-11-02: rozszerzone aliasy raportów, `config/aliases.toml` i generator
  propozycji `scripts.suggest_aliases` z logów (bez autoaktywacji i zapisów DB).
  Stooq: live na Pi oba endpointy PL/COM zwróciły HTTP 404; timeout 3 s,
  bez retry sieciowego i cooldown źródła 60 s. Ollama qwen2.5:1.5b odpowiada,
  ale pełny parser nie zmieścił się w 90 s, a ograniczony pełny prompt zwracał
  błędne decyzje. Krótki klasyfikator poprawnie rozpoznał dwa odczyty (22,73 s
  i 5,19 s), lecz pomylił mutację; dlatego lokalnie tylko allowlista odczytów,
  twarda blokada słów mutacji/negacji, walidacja Python i fallback Gemini.
  Profil JSON: kontekst 2048, 48 tokenów, temperature 0, keep_alive 30m;
  limit interpretera 60 s. Zimne ładowanie w pomiarze prostego promptu 19,84 s.
  Lokalnie Windows/SQLite: aliasy 155 passed, integracja routingu/LLM 398 passed;
  pełna regresja dostępna na Windows 1380 passed, 1 deselected (bez modułów
  POSIX backup/CI/deploy i znanego preview POSIX). Diagnostyka czysta.
  Dokładny diff na Pi w tymczasowym worktree, baza `62c1d50`: pełna regresja
  SQLite bez modułu backupu — 1470 passed (97,20 s). Live nowego parsera bez
  Gemini/wykonywania decyzji: wynik tygodniowy poprawny w 6,64 s, powtórnie
  4,58 s; pytanie o limity zwróciło `unknown` i zostało poprawnie odrzucone
  w 3,53 s (fallback przetestowany z mockiem). Generator propozycji z produkcyjnych
  logów wykonał tylko odczyt, wynik pusty. Worktree i patch usunięte.
  Bez testowej wysyłki Telegram ani zmian danych użytkownika.
  Runtime `c62fb9f` wypchnięty; CI full
  [41451660410](https://github.com/jakubskibicki/eclipsis/actions/runs/41451660410)
  — success (PostgreSQL / Python 3.11 i 3.12). Deploy
  [41451660379](https://github.com/jakubskibicki/eclipsis/actions/runs/41451660379)
  — success; SSH: `2026-11-02T13:20:16Z SUCCESS deployed c62fb9f`, zgodny pełny
  SHA checkoutu i znacznika. Bot `active`, `/health` i `/db-check` OK;
  efektywne `OLLAMA_MODEL=qwen2.5:1.5b`, `TELEGRAM_INTENT_LOCAL_TIMEOUT=60`.
  Live na wdrożonym kodzie: cztery aliasy OK; wynik tygodniowy z Ollamy
  poprawny w 4,64 s, bez Gemini i bez wykonania decyzji.

- 2026-11-02: usunięcie nieużywanych modeli `Report` / `PriceObservation`
  i zależności ochrony kasowania/testów. Historia cen nadal w `price_history`,
  briefingi w `briefings`; pole obserwacji raportu FX bez zmian.
  `init_db()` usuwa wyłącznie puste `reports` / `price_observations`, bez
  CASCADE; kontrola obu tabel przed DROP, odmowa przy danych, blokada i rollback
  PostgreSQL, idempotencja oraz brak odtworzenia przy kolejnych startach.
  Lokalnie Windows / izolowany SQLite: `python -m pytest
  tests/test_instruments.py tests/test_transactions.py tests/test_briefing_storage.py
  -q --disable-warnings` — 108 passed. Końcowa regresja Windows: 1341 passed,
  1 deselected; pominięto moduły backupu, CI/deploy wymagające POSIX i znany
  test preview ze ścieżką POSIX. Dokładny diff na Pi, bazowy SHA `22a8569`,
  tymczasowy worktree: pełna regresja SQLite bez modułu backupu — 1431 passed
  (95,87 s); powyższe trzy moduły na osobnej bazie PostgreSQL UTF-8 — 108 passed
  (76,81 s). Worktree, patch i baza testowa usunięte. Diagnostyka/składnia
  i `git diff --check` czyste. Preflight READ ONLY: obie tabele legacy po 0
  rekordów. Kopia przed DROP: prywatny `~/eclipsis-backups/` podkatalog
  `pre-drop-legacy-20261102T113728Z/database.dump`, 310189 bajtów, tryb 0600;
  dump z kontenera PostgreSQL i `pg_restore --list` OK. Bez live LLM i wysyłki
  Telegram. Commit runtime `55cb3aa` wypchnięty; CI full
  [41439110305](https://github.com/jakubskibicki/eclipsis/actions/runs/41439110305)
  — success (PostgreSQL / Python 3.11 i 3.12). Deploy
  [41439110454](https://github.com/jakubskibicki/eclipsis/actions/runs/41439110454)
  — success; SSH: `2026-11-02T11:46:43Z SUCCESS deployed 55cb3aa`, zgodny pełny
  SHA checkoutu i znacznika. Produkcyjny schemat ma 10 tabel, bez obu legacy;
  wszystkie aktywne modele mają tabele. `/health`, `/db-check`, `/instruments`,
  `/portfolio`, `/portfolio/fx-impact` — HTTP 200; bot `active`.
  Nieśledzone pliki i prywatna konfiguracja Pi zachowane.

- 2026-11-02: audyt routingu NL: oryginalne zapytanie (limit 1000 znaków,
  redakcja sekretów), wspólne ID, silnik, wynik/rodzaj błędu, metoda/akcje,
  confidence, potwierdzenie i latency. Alias/deterministic oraz próby lokalne,
  wewnętrzny fallback lokalny i fallback Gemini zapisują się w `routing.log`
  i istniejącej tabeli `logs` (`user_action=telegram.nl_routing`), bez nowej
  tabeli/migracji. Brak zapisu treści nieautoryzowanych/grupowych wiadomości.
  Drop-in `94-routing-audit.conf` włącza `LOG_TO_DB=true` dla hostowego bota.
  Redakcja JSON zachowuje strukturę; błędy zapisu DB nie blokują routingu.
  Audyt tabel Pi (READ ONLY, 12 tabel): `reports` pusta i bez konsumentów,
  `price_observations` pusta legacy z kontrolą kasowania, `transactions` pusta,
  ale aktywna przez CRUD. Szczegóły w `DATABASE_SCHEMA.md`; bez DROP/zmian danych.
  Testy lokalne Windows Python 3.13 / SQLite: moduły routingu/logowania/LLM
  — 447 passed; po strukturalnej redakcji moduły logging/LLM — 140 passed.
  Końcowa regresja Windows: 1335 passed, 1 deselected; pominięto moduły backupu,
  CI/deploy wymagające POSIX i znany test preview ze ścieżką POSIX.
  Pi Python 3.13.5 / izolowany SQLite: dokładny diff na bazie produkcyjnego
  `17605fb`, tymczasowy worktree, `python -m pytest
  --ignore=tests/test_database_backup.py -q --disable-warnings --tb=short`
  — 1425 passed (103,30 s); worktree i patch usunięte. Bez live LLM,
  testowej wysyłki Telegram ani zmian danych portfela. Wdrożenie przez
  push/workflow oraz smoke trwałego zapisu: oczekujące na potwierdzenie.

- 2026-11-02: diagnoza `/fx` przez SSH na Pi (`6511b38`): okres wpływu
  30.10–02.11 korzystał na obu granicach z kursów NBP 30.10, a nagłówek
  pokazywał dzienną zmianę 29.10–30.10. Zerowy FX był prawidłowy; niespójny
  był nagłówek. Nowe `period_fx_rates` pokazuje kursy początku/końca oraz zmianę
  zgodną z okresem wpływu. `daily_fx_rates` i obliczenia wpływu bez zmian.
  Regresje: weekend/stary NBP, kursy późniejsze niż okno, zmiana o 0,001,
  inverse/cross EUR, braki danych, API i fallback starszych payloadów.
  Windows Python 3.13.1 / izolowany SQLite: `python -m pytest
  tests/test_fx_reports.py tests/test_telegram_fx.py tests/test_telegram_preview.py
  -q --disable-warnings -k 'not test_preview_imports_and_renders_with_stdlib_only'`
  — 156 passed, 1 deselected. Pominięty istniejący test używa ścieżki POSIX
  jako `cwd` i na Windows zgłasza WinError 267.
  Pełna próba Windows (bez modułu backupu i tego testu): 1334 passed,
  80 failed w istniejących testach workflow wymagających Bash/POSIX
  (WinError 2; także nazwa pliku niedozwolona na Windows).
  Pi Python 3.13.5 / izolowany SQLite: dokładny diff na produkcyjnej bazie
  `6511b38`, tymczasowy worktree w `/tmp`, `python -m pytest
  --ignore=tests/test_database_backup.py -q --disable-warnings --tb=short`
  — 1415 passed (99,84 s), w tym wszystkie testy niedostępne na Windows.
  Worktree i patch usunięte; aktywne pliki bez podmiany. Diagnostyka edytowanych
  plików, składnia Pylance i `git diff --check` czyste.
  Bez osobnego lokalnego testu PostgreSQL, modułu backupu, live LLM i wysyłki
  Telegram. Commit runtime `bb4c0cb` wypchnięty na `main`; CI full
  [41429768587](https://github.com/jakubskibicki/eclipsis/actions/runs/41429768587)
  — success na PostgreSQL / Python 3.11 i 3.12. Deploy
  [41429768348](https://github.com/jakubskibicki/eclipsis/actions/runs/41429768348)
  — success. SSH: `2026-11-02T10:36:26Z SUCCESS deployed bb4c0cb`, zgodny pełny
  SHA checkoutu i znacznika wdrożenia, bot `active`, `/health` i `/db-check` OK.
  Live API: wszystkie cztery pary mają zgodne kursy początku/końca okresu
  i zmianę 0%; rendering nagłówka poprawny. Nieśledzone pliki Pi zachowane.

- 2026-10-29: `/results` — efekt FX rozbity per waluta ekspozycji.
  API: `fx_by_currency`, `fx_currencies` (bez PLN; FX w bazie zawsze 0),
  `fx_effect` pozostaje sumą. Telegram: wąska kolumna `W`, start `dd.mm.yy`,
  kolumny walut bez minimalnej szerokości 10, żeby kilka walut mieściło się
  w jednym wierszu monospace. Docs: `API_ENDPOINTS.md`, `TELEGRAM_INTERFACE.md`.
  Branch `cursor/results-fx-by-currency`; PR [#49](https://github.com/jakubskibicki/eclipsis/pull/49)
  (merge `1e6c126`) i follow-up [#50](https://github.com/jakubskibicki/eclipsis/pull/50)
  (merge `25477e0` na `origin/main`). Lokalnie Python 3.13.1 / izolowany SQLite:
  `python -m pytest -q tests/test_fx_reports.py tests/test_telegram_fx.py
  tests/test_telegram_aliases.py` — 214 passed (mocki, bez live).
  CI full + Deploy #49: runs 40943971273 / 40943971630 — success `1e6c126`.
  CI full + Deploy #50: runs 40948755267 / 40948755276 — success `25477e0`.
  Bez live Gemini/Ollama; smoke Telegram `/results` (4 waluty w jednym wierszu)
  i odczyt `deploy.log` / SHA na Pi nie były w tej sesji osobno potwierdzone SSH.

- 2026-10-29: czasy użytkownika w Europe/Warsaw (CET/CEST); zapis w DB nadal
  UTC naive. Nowy raport `GET /portfolio/results` + Telegram `/results`
  (20 tygodni ISO od poniedziałku: Wxx, start, efekt ceny/FX, Notowanie).
  Testy fx_reports/telegram_fx/aliases/error_handling zielone.

- 2026-10-29: `/portfolio` w stylu `/fx`/`/exposure` — tabela HTML z nazwami
  (bez tickerów; STOCK = ticker), kolumny Ilość/Średnia/Cena, ostrzeżenia cen
  pod tabelą. Watchlista bez zmian. Testy `tests/test_telegram_bot.py` zielone.

- 2026-10-29: `/exposure` — data stanu; łączny wynik portfela vs koszt nabycia
  (`avg_purchase_price`) w PLN i %, nie zmiana dzienna.

- 2026-10-29: `/exposure` w stylu `/fx` — tabela HTML `<pre>`, nazwy
  instrumentów (bez tickerów; STOCK zostaje tickerem), obcięte emitenci/
  UCITS/ETF, kolumny Wartość i Udział, waluty alfabetycznie z PLN na końcu.
  Preview i bot wysyłają HTML. Testy telegram FX/preview/aliases zielone.

- 2026-10-29: raport FX liczy zmianę po dniach notowania (`trading_date` /
  `timestamp`), nie po `fetched_at`. Okres w Telegramie to daty sesji.
  Komenda `/fx` (i aliasy) najpierw odświeża ceny, potem buduje raport;
  przy błędzie refreshu pokazuje ostrzeżenie i dane już zapisane.
  Endpoint `GET /portfolio/fx-impact` bez auto-refreshu. Walidacja lokalna:
  `tests/test_fx_reports.py`, `tests/test_telegram_fx.py`,
  `tests/test_telegram_aliases.py`, `tests/test_telegram_bot.py`,
  `tests/test_telegram_preview.py` — zielone na izolowanym SQLite.

- 2026-10-27: rozszerzony routing NL Telegram: restrykcyjny `IntentDecision`
  i centralna `CONFIRMATION_POLICY`. Odczyty i pytania korzystają z handlerów
  slash bez confirm; zapisy zachowują plan i confirm/cancel. Regexy oraz
  fallback local → Gemini tylko przy błędzie/niepoprawnym JSON/schemacie
  pozostają; niska pewność i braki wymagają doprecyzowania bez fallbacku.
  Zachowano wieloetapowe `ActionPlan`; rejestracja instrumentu nadal tylko
  przez zweryfikowane wyszukiwanie i potwierdzony plan, bez nowych aktualizacji.
  Python 3.12, izolowany SQLite: moduły Telegram, formatowanie i kontrakty
  briefingów — 422 passed; `python -m pytest -q` — 1244 passed.
  Smoke offline: odczyt/ask bez confirm, zapis z confirm, niska pewność
  bez wykonania. `git diff --check` i skan sekretów czyste; przegląd kodu
  bez istotnych uwag. Bez nowych zależności, wywołań live i wdrożenia na Pi;
  PostgreSQL i jakość/latencja rzeczywistych modeli nie były testowane.

- 2026-10-27: deterministyczne aliasy Telegram dla `/daily` (obie listy lub
  wybrana lista), `/fx`, `/exposure` i `/quota`, przed parserem mutacji.
  Komendy slash i dotychczasowe raporty w `/ask` zachowuja pierwszenstwo.
  „Pokaz mi portfel dzis” i „pokaz pozycje” oznaczaja `/exposure`.
  Log `nl_alias` zawiera tylko dopasowana fraze i komende. Python 3.12,
  izolowany SQLite: `python -m pytest -q tests/test_telegram_aliases.py
  tests/test_telegram_fx.py tests/test_telegram_bot.py
  tests/test_telegram_actions.py` — 348 passed. Bez wywolan uslug live
  i bez wdrozenia na Pi.

- 2026-10-26: lokalna poprawa `/fx`: zwarta tabela HTML `<pre>` z nazwami
  instrumentow ucinanymi do stalej szerokosci, bez tickerow i nazw emitentow;
  waluty alfabetycznie, PLN na koncu. API raportu dodaje nazwe katalogowa,
  `/exposure` bez zmian. Walidacja lokalna: `tests/test_fx_reports.py`
  + `tests/test_telegram_fx.py` — 52 passed; diagnostyka plikow i `git diff --check`
  czyste. Zmiana lokalna, przed CI/deployem.

- 2026-10-26: follow-up do [#28](https://github.com/jakubskibicki/eclipsis/pull/28),
  na bazie merge c4aaf92. PR zawieral juz implementacje i regresje; nieodhaczona
  walidacja nie oznaczala braku wykonanej pracy. Bazowe testy celowane: 152 passed.
  Potwierdzone luki: blad opcjonalnego lookupu nazwy przerywal CRUD lub refresh
  cen. Lookup jest teraz izolowany savepointem, bez flush/commit/rollback
  transakcji wywolujacego; po bledzie log zachowuje ticker i pola operacyjne.
  Dodano regresje awarii SQL, zachowania oczekujacych zapisow i schedulera.
  Rendering/dostawa byly poprawne: rozszerzono tylko testy nazw do 255 znakow,
  tickerow do 20 znakow, HTML/Markdown, backslashy i emoji w kontynuacjach.
  Python 3.12.3, SQLite oraz osobny lokalny PostgreSQL 16.15 UTF-8:
  `python -m pytest -q tests/test_briefing_manual.py tests/test_logging.py
  tests/test_price_integration.py tests/test_telegram_formatting.py` — 171 passed
  na kazdej bazie. `python -m pytest -q` — 969 passed na kazdej bazie;
  SQLite dodatkowo z flagami coverage z CI — 94%. PostgreSQL przez
  `TEST_DATABASE_URL` wskazujacy wylacznie tymczasowa baze `eclipsis_test`.
  Poczatkowy blad SQL_ASCII tymczasowej bazy usunieto przez utworzenie jej w UTF-8.
  Pozostaly ostrzezenia deprecacji FastAPI/SQLAlchemy. Brak osobnych konfiguracji
  lint/type/build; bez nowych zaleznosci, wdrozenia i wywolan uslug live.
  CI po merge #28: sukces; starszy run PR 40294265042: failure, API zwraca
  0 jobs/brak logow, szczegoly checkow: 403 — przyczyna niepotwierdzona.
  Kontrola sekretow: 0 wykryc; CodeQL Python: 0 alertow; przeglad diffu:
  bez problemow blokujacych. Smoke offline: fallback AAPL po bledzie SQL
  zachowal zapis; `Briefing Apple & <Inc.> AAPL` dalo escapowany naglowek HTML.
  Follow-up #29: zdalne CI 40297796317 ma `action_required` i 0 jobs;
  wymaga zatwierdzenia w GitHubie, nie jest zaliczonym zdalnym testem.

- 2026-10-26: nazwy instrumentow towarzysza tickerom w logach CRUD, researchu
  i odswiezania cen (rowniez scheduler/fallback). Notatki maja tytul i pierwszy
  naglowek `Briefing <nazwa> <ticker>`; brak nazwy daje sam ticker, bez duplikacji.
  Nazwy sa escapowane w Markdown/Telegram HTML; kontynuacje rezerwuja miejsce
  na tytul w limicie wiadomosci. Bez migracji danych ani nowych zaleznosci.
  Python 3.12, izolowany SQLite: `python -m pytest -q
  tests/test_briefing_manual.py tests/test_briefing_storage.py
  tests/test_telegram_formatting.py tests/test_briefing_contracts.py
  tests/test_telegram_bot.py tests/test_llm_services.py` — 296 passed.
  Testy logowania/CRUD/cen — 369 passed; po dodatkowej regresji malych liter
  w sciezce portfolio/watchlisty testy logowania/portfolio/watchlisty — 92 passed.
  Przyklad offline potwierdzil `Briefing Apple Inc. AAPL` i log z nazwa/tickerem.
  Bez wdrozenia, produkcyjnego researchu, wywolan API ani wysylek Telegram.

- 2026-10-19,12:34:25Z: FINAL wdrozenia quota/fallback/4miejsca:
  a818343 wypchniety na main; CI39252754158 SUCCESS deployed dokladnie tenSHA.
  Powdrozeniowo potwierdzone PostgreSQL:portfolios/transactions quantity13,4,
  avg_purchase_price/price17,4. API zwraca cztery miejsca; health i db-check200,
  bot active. Efektywnie tylkoGemini3.1Lite, lokalnyinterpreter15s,
  cloudintentGemini3.1Lite15s. Quota bez Monitoringu. Kopia przed migracja
  zweryfikowana; rekordow wymagajacych zaokraglenia0. Brak live wywolan
  modeli lub testowych zapisow do portfolio/watchlisty w tej zmianie.
  Testy879Windows/880PiSQLite/235osobnyPostgreSQL; tymczasowe bazy i worktree
  usuniete. Szczegoly kopii i zakresu ponizej. Produkcyjna migracja zakonczona.

- 2026-10-19: operator zatwierdzil commit/push/CI dla quota bez Monitoringu,
  fallbacku interpretera i precyzji4/4 oraz rezygnacje z Gemini3.8.
  Quota nie tworzy ani nie odczytuje CloudMonitoring. Lokalny interpreter
  ma15s; po awarii/pustym lub niepoprawnym JSON/schemacie jedna proba
  Gemini3.1Lite15s bez Search/routera, purpose intent_parse, bez automatycznego
  wykonania planu. Niepewnosc lub brak danych wymagaja doprecyzowania.
  QuantityNUMERIC13,4; cena jednostkowa/avgNUMERIC17,4; sumy nadal18,2.
  Migracja przy init_db jest idempotentna i odmawia utraty precyzji.
  Testy Windows879passed/1deselected (newline), backupfcntl pominiety.
  Exact diff Pi SQLite880passed; osobny PostgreSQL235passed, testowa baza
  i worktree usuniete. Preflight produkcyjny:0wartosci do zaokraglenia.
  Zweryfikowany dump PostgreSQL16:prywatny pre-precision-migration/
  20261019T122655107305Z/database.dump,56130bajtow,pg_restore --listOK.
  Pierwsza kopia hostPG17 nie przeszla weryfikacji PG16, nie zostala uzyta.
  Prywatny GEMINI_API_MODELS ustawiony tylko na3.1, reszta i tryb pliku
  zachowane. Kod przygotowany do CI; stan wdrozenia dopisz po sukcesie.
**Następne zadanie: (1) na Pi potwierdzić `SUCCESS deployed 25477e0` w `deploy.log`, zgodny SHA checkoutu i `active` dla `eclipsis-telegram`; (2) smoke Telegram `/results` z portfelem wielowalutowym — kolumny FX bez PLN, daty `dd.mm.yy`, wszystkie waluty w jednym wierszu; (3) potem wrócić do ręcznego `/daily` i oceny treści briefingu v2 (bez schedulera/auto-retry; pełna weryfikacja faktów poza zakresem).**
Ten plik jest trwałym źródłem stanu projektu, nie automatycznie aktualizowanym
cache. Po każdej sesji zapisujemy tu wynik, dowody, blokery i następny krok.

- 2026-10-29 (rejestr): sesja `/results` FX per waluta — dowody powyżej
  (PR #49/#50, lokalne 214 passed, CI/Deploy success dla `25477e0`).
  Powiązane prace tego dnia już wcześniej odnotowane w changelogu na górze:
  CET/CEST + pierwszy `/results`, `/portfolio` tabela, `/exposure` wynik vs koszt,
  FX po dniach notowania + refresh przed `/fx`, backfill historyczny cen.
  Ta sesja nie powtarza ich walidacji.

- 2026-10-19,11:22:16Z: FINAL wymiany Bielika: commit23de89a wypchniety
  do main za zgoda operatora; CI39243806585 zakonczone SUCCESS deployed23de89a.
  Zarzadzany drop-in93-local-model.conf wybiera qwen2.5:1.5b, bot active.
  Prywatny OLLAMA_MODEL zmieniony na ten sam tag; inne klucze i uprawnienia
  zachowane, kopia prywatna w artefaktach model-replacement. Po weryfikacji
  usunieto Bielika i testowego Qwena0.5b. ollama list zawiera tylko1.5b986MB;
  dostepny RAM1.9GiB z3.7GiB. Powdrozeniowa rzeczywista fabryka Ollama JSON
  poprawnie rozpoznala usun z watchlisty BSP w82.414s. To dzialajacy,
  ale nadal wolny fallback dla swobodnego NL; typowe komendy obsluguja regexy.
  Gemini i dane portfolio/watchlisty/briefingow bez zmian. Artefakty prywatne
  model-replacement/qwen-swap-20261019T110258194655Z zawieraja konfiguracje,
  weryfikacje i post-deployment-smoke.json. Brak preloadu i zmian keep_alive.
- 2026-10-19: operator zatwierdzil wymiane Bielika oraz dopasowanie promptu
  i wdrozenie przez commit/push/CI. Pi ma3.7GiB RAM. Pobrano oficjalnego
  Qwen2.5:1.5b Q4_K_M986MB, runtime1.17GB. Minimalne powiedz ok zwrocilo
  niepusty tekst w11.374s lacznie z ladowaniem5.174s. Stary prompt nadal
  timeout120s. Testowany0.5b398MB miesci sie, ale popelnial bledy semantyczne
  i schematu; nie jest wybranym modelem produkcyjnym.
  Po zatwierdzeniu skrocono PROMPT, zachowujac ActionPlan i potwierdzenia,
  a JSON wlaczono tylko w interpreterze Ollamy. Trzy live proby Qwena1.5b
  z krotkim promptem i format=json:3/3 poprawne,54.851/29.080/33.746s,
  bez Gemini i mutacji danych. Prywatne artefakty model-replacement/
  qwen-swap-20261019T110258194655Z. Zarzadzany drop-in93-local-model.conf
  wybiera nowy model. Regresja uslug/parsera/Telegram255passed; pelna Windows
  862passed,1deselected(nazwa newline),backup pominiety przez fcntl.
  Exact diff wzgledem produkcji43aede4 przetestowany w osobnym worktree
  na Pi:863passed (backup pominiety); worktree usuniety. Diagnostyka bez bledow.
  To stan przygotowania: wdrozenie i usuniecie Bielika wymagaja jeszcze
  potwierdzenia CI, efektywnej konfiguracji i stanu modeli.
- 2026-10-19: dwie osobno zatwierdzone proby minimalnego powiedz ok na juz
  zaladowanym Bieliku. Bez raw:HTTP200,responsepusty,stop,10.392s,66input/10eval.
  Z raw=true:HTTP500 prediction aborted, token repeat limit reached.
  Ollama log:4tokeny wejscia,okolo130generowanych/1.9tokena/s,czasokolo69s.
  Brak ponowienia po bledzie. Raw nie naprawil generowania; plain prompt nie
  gwarantuje natywnego formatu rozmowy, odziedziczone stop bez zmian.
  Bez Gemini i trwalych zmian konfiguracji/modelu. Szczegoly w porownaniu.
- 2026-10-19: po uwadze o cold start wykonano tylko Bielika z jawnym
  preloadem41.472s i potwierdzeniem /api/ps. Rozgrzewka8tokenow dala pusty
  tekst/length (limit diagnostyczny zbyt niski). Druga proba na juz zaladowanym
  modelu:preload0.344s,rozgrzewka64tokeny4.853s,rzeczywiste eval10tokenow,
  responsepusty/done_reasonstop; load4.739ms,cache70/71tokenow. Brak gotowosci,
  wiec NIE uruchomiono12komend i nie oceniamy jakosci interpretera.
  /api/show ujawnia template ze znacznikami Llama3 i stopami na naglowkach,
  jawne<s> i add_bos_tokentrue (wczesniej ostrzezenie doubleBOS). Zgodnosc
  z oryginalem niepotwierdzona, HF401. Podejrzenie integracji, nie rozstrzygniecie.
  Bez Gemini i zmian licznikow (dzienny17), danych, konfiguracji, modelu
  lub restartu. Tymczasowe keep_alive15m, finalny pusty request bez override.
  Prywatne bielik-warm-probe/bielik-warm-20261019T102235326165Z oraz
  bielik-warm-20261019T102456750244Z. Szczegoly w porownaniu modeli.
  Rekomendacja zamiany lokalnego modelu na podstawie cold testu przedwczesna;
  nastepny krok to weryfikacja szablonu i poprawnej krotkiej odpowiedzi.
- 2026-10-19: zatwierdzony test interpretera na12 poleceniach z pominieciem
  regexow i bez wykonania akcji. Bielik1.5bQ8:2 timeouty120s,10 pominietych
  przez bezpiecznik. Ollama health200, zimne ladowanie42.09s, zadania przerwane
  w trakcie przetwarzania wejsc1276/1279tokenow; jakosc odpowiedzi niezmierzona.
  Gemini3.1Lite bez Search:12/12 JSON i schema,9/12 pelnego kontraktu,
  mediana1.039s, oryginalne usun z watchlisty BSP poprawnie w1.876s.
  Odstepstwa: zgubiony sufiks symbolu ETF, zbedna odmowa nazwy i format
  missing_fields przy poprawnie wykrytych brakach. Offline prepare_plan na
  fikcyjnym katalogu zaakceptowal9 propozycji i zatrzymal3 do doprecyzowania.
  Ledger intent_parse:12 HTTP200,9154input+970output=10124tokeny,Search0.
  Dzienny5->17, Search pozostalo70/4000 (19+51), memberships/briefingi bez zmian.
  Prywatne artefakty intent-model-probe/intent-probe-20261019T100803895824Z;
  szczegoly w GEMINI_MODEL_COMPARISON_2026-10-16.md. Brak wdrozenia fallbacku,
  konfiguracji, restartu i wysylek Telegram. Pozostaje decyzja o glownym
  interpreterze lub krotkim timeout lokalnym i doprecyzowaniu kontraktu.
- 2026-10-19: zatwierdzony test fazy research daily dla VWCE.DE z watchlisty:
  po jednym wywolaniu 3.1 Lite i 3.8, identyczny produkcyjny prompt i wrapper,
  as_of09:46:01Z, poprzedni briefing8, raportowany18.10 bez przesuwania sesji.
  Dokladnie2 HTTP200, brak groundingMetadata w obu surowych odpowiedziach,
  mimo tools.google_search w obu requestach. Body identyczne (SHA w porownaniu).
  Lite2.835s/1621tokenow, 3.8 31.525s/6274tokenow. Lite zmienil date na16.10
  i podal niepotwierdzone ceny; 3.8 utrzymal18.10, ale brak zrodel nadal.
  Brak niezaleznej weryfikacji tresci rynkowych. Cel ledgeru daily_model_probe,
  2 zdarzenia, dzienny3->5, budzet64->70/4000 (19metadane+51szacowane),
  pozostalo3930. Watchlista/portfolio bez zmian; briefingi nadal14, maxid14.
  Bez retry/fallbacku, modelu produkcyjnego, wdrozenia i wysylek Telegram.
  Prywatne artefakty daily-model-probe/daily-probe-20261019T094601668706Z.
  Szczegoly w GEMINI_MODEL_COMPARISON_2026-10-16.md. Oba modele umieja Search
  w pytaniu NBP; nastepna diagnoza musi izolowac prompt/kontekst daily.
- 2026-10-19: zatwierdzony live test Search: jedno identyczne pytanie o swieza
  tabele A NBP na 3.1 Lite, 3.6 i 3.8. Dokladnie 3 HTTP 200, bez retry/fallbacku
  i bez zmiany produkcyjnego modelu lub wysylek Telegram. Search potwierdzony
  we wszystkich trzech: queries/chunks 2/4, 3/3, 2/2. Czas 3.106/11.875/19.758 s,
  total tokens 511/2494/2601. Dane tabeli i trzy kursy zgodne z archiwum NBP.
  Zapisano 3 zdarzenia celu search_model_probe, dzienny licznik 0 -> 3,
  budzet metadane + szacunki 57 -> 64/4000 (19 + 45); pozostalo 3936.
  Artefakty prywatne: search-model-probe/search-probe-20261019T093819046141Z.
  Lite potrafi uruchomic Search; to nie byl prompt daily i nie rozstrzyga
  przyczyny jego ostrzezen. Wyniki w GEMINI_MODEL_COMPARISON_2026-10-16.md.
- 2026-10-19: po korekcie operatora połączono polskie formatowanie `/quota`
  z nowym naliczaniem: metadane API + szacunki, bez importu billingowego.
  Historyczny billing pozostaje w bazie, ale nie wpływa na snapshot, limit,
  rezerwacje ani domyślne raporty CLI. Operator przekazuje billing do Copilota
  okresowo wyłącznie do porównań. Przykład: 12 + 15 * 3 = 57/4000,
  pozostało 3943; faktor nadal GEMINI_SEARCH_RESERVATION=3. Znane zapytania
  nie są mnożone. Bez migracji i przepisywania historycznych rekordów.
  Polski układ: Status limitów, Search, Gemini (licznik dzienny Pacific/model),
  tabela celów API/Search/Szacowane, konfiguracja ON/OFF i monitoring.
  Ten sam format po daily. Testy Telegram/ledger/manual: 184 passed;
  pełna regresja Windows: 855 passed, 1 deselected (znany test nazwy pliku
  z newline), backup pominięty przez fcntl. Diagnostyka bez błędów.
  Lokalnie, bez commita/push/wdrożenia i bez live API. Produkcyjna baza bez zmian.
  Poniższy angielski szkic jest historyczny i został zastąpiony tą wersją.
- 2026-10-19: lokalnie przygotowano kompaktowy `/quota` według wzoru operatora:
  Quota status, Search (used/remaining/queries), Gemini (responses/estimated
  units), HTTP (attempts/failed), warunkowe Notes. Ten sam format po `/daily`.
  Okno wszystkich liczników: 30 dni; bez tabeli celów, konfiguracji i szczegółów
  GCP. Nowy agregat rejestru odróżnia odpowiedzi success, wysłane próby HTTP,
  błędy, brak dodatnich Search queries i historycznie nieznane wysłanie HTTP.
  Brak migracji i zmian naliczania budżetu; estimated units pozostaje wyłącznie
  częścią szacowaną, nie całym used. Niedostępne dane oznaczane unavailable.
  Regresja Telegram/ledger/manual: 181 passed; końcowe testy quota: 15 passed.
  Pełna regresja Windows: 852 passed, 1 deselected (znany test nazwy pliku
  z newline); backup pominięty przez zależność fcntl. Diagnostyka bez błędów.
  Bez live Gemini/Telegram, commita, push i wdrożenia; produkcyjna baza bez zmian.
- 2026-10-18: zdarzenia Gemini mają `purpose` i `http_sent`; `ask` jest
  domyślne, a instrument lookup i daily briefing ustawiają własne etykiety.
  `/quota` pokazuje próby HTTP, Search i szacunki wg purpose za rolling 30 dni;
  dzienny limit API pozostaje globalny. Commit `421e4cd` wdrożono o 19:21:46Z,
  a follow-up `10e3423` o 19:32:39Z; oba workflow zakończyły się SUCCESS.
  Pełna suite z finalnym diffem na Raspberry/Python 3.13: 843 passed. Odczyt
  `scripts.llm_usage_report --days 1` zastosował migrację kolumn purpose/http_sent
  na produkcyjnej bazie; raport przed backfillem: 49 billing + 12 API + 33
  szacowane = 94/4000. Nie było wywołania Gemini/Telegram ani zmiany `.env`.
  Backfill oznaczył historyczne success/HTTP status jako wysłane, a błędy bez
  statusu pozostają jawnie nieznane; pełna suite Pi na diffie follow-up również
  843 passed. Raport po backfillu: `legacy` 17 eventów/17 HTTP/0 unknown,
  12 Search, 33 szacowane; rolling budget nadal 94/4000, units bez zmian.
  Worktree testowy usunięty, usługa active, API/DB healthy; `.env` bez zmian.
  Windows: 842 passed; jeden niezwiązany `OSError` w
  `tests/test_deploy_workflow.py` (fixture z newline w nazwie pliku).
  Bez live Gemini/Telegram; raport i agregat były read-only poza idempotentną
  migracją/backfillem metadanych.
- 2026-10-18: uproszczono `/quota` po uwagach operatora. Usunięto osobny wiersz
  zaimportowanego baseline billingowego (wartość pozostaje w sumie limitu),
  powtórzone zakresy czasu i objaśnienia o billing/allowance. W Telegramie
  tabelka jest monospace HTML: cel, wywołania HTTP, queries z metadanych
  odpowiedzi Gemini i szacowane jednostki; nieznany historyczny HTTP status
  pokazywany jest tylko, gdy > 0. Windows: ledger/quota + Telegram 128 passed.
  Raspberry Pi, exact diff w worktree `762fa82`: pełna suite 845 passed.
  Commit `f39d9b2` wdrożono o 20:34:20Z (workflow SUCCESS); usługa active,
  `.env` bez zmian. Bez wywołań Gemini/Telegram. Tabela w Telegramie używa
  escapowanego HTML `<pre>`; długie raporty zachowują plain-text chunking.
- 2026-10-18: diagnoza 503 po zaakceptowaniu propozycji PZU. Search zwrócił
  giełdowy symbol `PZU`/WSE, ale router cen używa dla GPW sufiksu `.WA`:
  `PZU` kieruje do Twelve Data/Yahoo, `PZU.WA` do Stooq/Yahoo. Read-only quote
  z produkcyjnego routera dla `PZU.WA` zwrócił PLN z Yahoo (data 2026-10-16);
  nie dodano nic do portfela ani katalogu. Kod normalizuje teraz bare ticker
  WSE/GPW do `.WA` i ponownie waliduje DTO. Testy lokalne parser/katalog/ceny:
  242 passed; pełna suite Pi w worktree `10e3423` + diff: 843 passed.
  Bez live Gemini/Telegram; zmiana jeszcze przed commit/push/deploy.

## Decyzje

- 2026-10-19: lokalna poprawka `/watch SYMBOL`: wspólne mapowanie z tekstowym
  dodawaniem do watchlisty i portfela zamiast zapisu samego symbolu.
  Nieznany instrument jest wyszukiwany przez istniejący Google Search;
  po Zatwierdź bot rejestruje go w `instruments`, następnie dodaje do watchlisty.
  Testy z fikcyjnymi metadanymi `7XPS.DE`/`BSP` potwierdzają wybór dla
  `/daily SYMBOL` i `/daily watchlist`; anulowanie nie zapisuje obu tabel.
  Regresja Telegram/manual: 226 passed przed rozszerzeniem przypadków;
  finalne przypadki mapowania/anulowania: 5 passed. Pełna lokalna regresja
  Windows: 855 passed, 1 failed (znany test deploy workflow tworzy nazwę
  pliku z newline, niedozwoloną na Windows); backup pominięty przez `fcntl`.
  Diagnostyka zmienionych plików Python bez błędów. Bez live Gemini/Telegram,
  wdrożenia, commita i zmian produkcyjnej bazy. Starsze wpisy watchlisty bez
  katalogu nadal wymagają uzupełnienia; niskopoziomowe API list bez zmian.

- 2026-10-18: lokalna poprawka NL po zgloszeniu PZU: kazdy tekst bez `/`
  trafia najpierw do interpretatora; slash pozostaje sciezka komend.
  Parser obsluguje `do portfolio`/`do portfela`, `akcje`/`akcji` i dane po
  nazwie, np. `dodaj PZU do portfolio 144 akcje po 51.70`. Brak ilosci/ceny
  daje doprecyzowanie. Rozpoznana operacja zapisu przez `/ask` jest odrzucana
  bez modelu, z informacja o braku zapisu i poleceniem wyslania tekstu bez
  `/ask`. Plan nadal wymaga Zatwierdz; brak zgadywania symbolu/metadanych.
  Test z izolowanym backendem potwierdza zapis 144/51.70 dopiero po callbacku,
  widocznosc w `/portfolio` i wybor pozycji przez `inspect_targets` dla daily.
  Odczyt Pi: brak PZU w katalogu i w portfelu; cytowana odpowiedz `/ask`
  nie potwierdzala wykonania operacji. Nie dopisywano danych produkcyjnych.
  Regresja Windows/SQLite: 798 passed (`--ignore=tests/test_database_backup.py`,
  backup wymaga `fcntl`); sciezka NL/Telegram/manual/contracts: 228 passed.
  Bez nowych wywolan modeli/Telegrama, bez wdrozenia i commita tej poprawki.
- 2026-10-18: przygotowano trwale wdrozenie rezerwy 3 przez integracje
  zmian Search z nowszym `main` (`87470bf`). Zachowano rozszerzone `/daily`
  i akcje Telegram. Workflow instaluje teraz takze drop-in Search z repo,
  z uprawnieniami 0600, przed daemon-reload/restartem. Test workflow: 37 passed;
  pelna regresja Windows/SQLite: 788 passed, z pominieciem backupu (`fcntl`).
  Zintegrowany commit jest przeznaczony do transferu Git na Pi; ponizszy opis
  roboczej nakladki dokumentuje poprzedni etap wdrozenia.
- 2026-10-18, 10:55 UTC: na polecenie operatora rezerwa Search zmieniona
  z 4 na 3 i wdrozona recznie na Pi. Zachowano nowszy kod produkcyjny
  `87470bf` (rozszerzone `/daily` i akcje Telegram); zintegrowano tylko licznik,
  sekcje raportu i powiazane testy. Nie nadpisywano innych funkcji bota.
  Brak mnoznika na zapytania; billing, obserwacje API i szacunki oddzielnie.
  Pelen pytest Pi: 802 passed (SQLite, mocki API, Python 3.13).
  Proces systemd po restarcie active; odczyt /proc potwierdzil limit 4000
  i rezerwe 3. Raport produkcyjny: 49 billing + 7 API + 24 szacowane = 80,
  pozostalo 3920. Dane do 17.10 daja 77; dodatkowy wpis 18.10 to 111 input,
  135 output i 3 szacowane Search (brak metadanych; nie objety CSV operatora).
  Agent nie wykonywal generacji Gemini ani testowych wysylek Telegram.
  Historia DB nie zostala przepisana ani uzgodniona z billingiem.
  Kopia plikow/drop-in sprzed wdrozenia: `/tmp/eclipsis-search3.vvsbxvYr/`.
  Wdrozenie jest nakladka robocza na Pi, bez commita/pusha; przed kolejnym
  automatycznym deployem trzeba zintegrowac ja z nowszym main.
  Ponizszy wpis o rezerwie 4 i braku wdrozenia opisuje poprzedni etap.
- 2026-10-18: lokalnie przygotowano zmiane polityki Search: rezerwa 4 zamiast
  32, bez mnoznika 1.2 i bez minimum 1 przy jawnym zerze. Margines pozostaje
  w limicie 4000 wobec referencji 5000. Raport CLI, `/quota` i raport po
  `/daily` rozdzielaja billing zaimportowany, obserwacje API (nie billing)
  oraz szacunki/rezerwy. Bledy zachowuja co najmniej rezerwe, nieslane proby
  zwalniaja ja. Stare wpisy sa przeliczane przy odczycie i kontroli budzetu,
  bez nadpisywania historii. Dla odczytanych danych Pi: 49 billing + 7 API
  + 28 szacowane = 84 zamiast 293; CSV GCP wykazuje 61 jednostek za 15-17.10,
  nie wykonano automatycznego uzgodnienia z billingiem. To szacunek, nie faktura.
  Testy Windows/SQLite: `python -m pytest -q tests/test_gemini_usage.py
  tests/test_telegram_bot.py` - 102 passed; regresja adapterow/kontraktow/deploy
  - 255 passed; pelna dostepna na Windows: `python -m pytest -q
  --ignore=tests/test_database_backup.py` - 687 passed (backup wymaga `fcntl`).
  Bez nowych wywolan live Gemini/Telegrama. Bez wdrozenia
  i zmian produkcyjnej bazy; przy wdrozeniu wymagany drop-in 4000/4 i restart.
  Ponizsze wpisy z 17.10 zachowuja historyczne wartosci starej polityki.
- 2026-10-17: `/daily [portfolio|watchlist|SYMBOL]` wybiera obie listy, jedna
  liste lub jeden sledzony symbol. Usunieto ograniczenie 1+1; pozostaja
  deduplikacja, jawny katalog, Search opt-in, budzet i brak retry. Symbol tylko
  w katalogu wymaga dodania do portfolio/watchlisty. Quota jest probowane
  w `finally`, takze po blednych argumentach i bledzie transportu.
- 2026-10-17: po `/daily` bot automatycznie wysyla raport `/quota` po
  notatkach instrumentow, takze po zgloszonym bledzie generowania. Odczyt
  lokalnych licznikow nastepuje po przebiegu; Monitoring zachowuje swoje
  opoznienia/UNKNOWN. Wspolny helper dla `/quota` i `/daily`, zwykly tekst,
  dlugie raporty dzielone bez obcinania. Blad transportu bez retry.
  Bez dodatkowych wywolan Gemini i bez zmian CLI/schedulera.
- 2026-10-17: stale instrukcje aktywnej sciezki Gemini przeniesiono do
  `config/prompts.toml`: `daily_research` dla briefingu i `gemini_request`
  dla wspolnej daty/stylu `/ask` i `/daily`. Dane instrumentu i daty sa
  podstawiane przez kod; ostrzezenia wyjsciowe pozostaja w aplikacji.
  Plik odczytywany przy kazdym zapytaniu, bez restartu po zmianie tresci.
  Opcjonalny `ECLIPSIS_PROMPTS_FILE` pozwala uzyc prywatnego pliku poza repo.
  Wymagane znaczniki sa walidowane przed HTTP i rezerwacja budzetu.
- 2026-10-17: testy plikowych promptow na Pi: pelna regresja 696 passed na
  SQLite. Pokryto zmiane tresci bez restartu, wspolny/daily prompt, brak lub
  niepoprawny TOML, znaczniki, UTF-8 BOM, doslowne dolary i inny katalog pracy.
  Bez nowych wywolan live Gemini/Telegrama; dotychczasowy workflow bez zmian.
- 2026-10-17: dodano `/daily` bez argumentow do prywatnego Telegrama i pomocy
  `/start`. Po sprawdzeniu uzytkownika/czatu komenda uruchamia istniejacy runner:
  tylko 3.1 Lite, timeout 90 s, jeden research na unikalny instrument, osobna
  wysylka, ostrzezenia Search, bez Ollamy/Bielika i automatycznego retry.
  Bledy sa raportowane w Telegramie. Nie dodano schedulera, rejestracji
  katalogu z komendy ani rozszerzenia obecnego limitu 1 portfolio + 1 watchlist.
  Obsluga synchroniczna, podobnie jak `/ask`; inne komendy czekaja na koniec.
- 2026-10-17: walidacja `/daily` na mockach, bez nowych live wywolan Gemini
  i bez wysylania testowego briefingu. Pelna regresja Pi: 686 passed (SQLite).
  Siedem testow `/daily` na wydzielonym PostgreSQL: 7 passed. Prawdziwy runner
  z mockowanym API zapisuje i dostarcza dwie osobne notatki, takze przy braku
  Search pierwszej; uprawnienia, argumenty, pomoc i brak retry sprawdzone.
- 2026-10-17: wdrozono uzgodnione v2: jedno zapytanie Lite per unikalny
  instrument, odpowiedz tekstowa bez narzucania JSON/schematu. Python zapisuje
  tresc i przygotowuje Telegram, bez drugiego AI, Ollamy ani Bielika. Kazdy
  instrument ma osobna wiadomosc oraz wlasny status dostarczenia.
- 2026-10-17: brak dodatnich queries/chunks oznacza ostrzezenie przy
  instrumencie, NIE przerwanie calego briefingu. Tekst pozostaje `partial`;
  skrot i summary_bullets zachowuja ostrzezenie, nie historyczne twierdzenia.
  Brak metadanych nadal zachowuje rezerwacje Search. Bledy bazy/budzetu/API
  nie sa obchodzone. Dluga wiadomosc jest dzielona tylko dla danego instrumentu,
  z powtorzonym symbolem i ostrzezeniem. Brak automatycznego retry/resendu.
- 2026-10-17, 16:27:19-16:27:28 UTC: live v2, 2 HTTP 200, model 3.1 Lite.
  Input 529 + 533 = 1062, output 599 + 982 = 1581, total 2643; thinking
  brak pola. Search po 2 queries, budzet ochronny 223 -> 229/4000. Dwie
  osobne wiadomosci przyjete przez Telegram. Notatki 4/5 i digest 6 maja
  delivery_status `sent`, status tresci `partial`; stare failed bez zmian.
  Fingerprinty portfela i watchlisty niezmienione; bot przywrocony active.
  Brak niezaleznej weryfikacji wszystkich twierdzen finansowych. Prywatny wynik:
  `~/.local/state/eclipsis/manual-briefing/20261017T162719859319Z/`.
- 2026-10-17, 16:03:57-16:04:04 UTC: kontrola 2 wywolan Lite bez retry,
  fallbacku i Telegrama. Ten sam instrument, kontekst, daty, zasady researchu
  i ustawienia API; zmiana zadania formatowania: zwykly tekst vs obecny JSON
  ze schematem. Tekst: input/output 529/626, Search queries/chunks/supports
  3/12/10. JSON: 1337/736, grounding brak rowniez w surowej odpowiedzi HTTP.
  Parser nie gubi metadanych. Search dziala dla tekstu; glowny trop to
  instrukcja formatu/schemat/dlugosc, nie awaria deployu. Jedna para nie
  dowodzi uniwersalnej przyczyny ani poprawnosci faktow. Brak zmian runnera.
  Budzet ochronny 187 -> 223/4000, bot active. Szczegoly:
  [GEMINI_MODEL_COMPARISON_2026-10-16.md](GEMINI_MODEL_COMPARISON_2026-10-16.md).
- 2026-10-17: dodano jawny runner recznego briefingu dla jednej pozycji portfela
  i jednej watchlisty, deduplikowanych po instrumencie. Model tylko 3.1 Lite,
  maks. 2 wywolania bez retry/fallbacku. Podglad bez AI, jawna rejestracja
  brakujacych metadanych katalogu, zapis notatek i digestu, opcjonalne prywatne
  dostarczenie Telegram. Bez zmian ilosci/cen portfela ani watchlisty.
- 2026-10-17, 15:24:33 UTC: wykonano dokladnie 2 HTTP 200 z Lite. Input
  1304 + 1308 = 2612; output 602 + 919 = 1521; razem 4133 tokeny;
  thinking brak pola. Search queries brak metadanych, nie mierzone zero.
  Zachowano 2 rezerwacje po 32: budzet 59 -> 123/4000, pozostalo 3877.
  Nie wlaczano dodatkowych platnych uslug ani nie zmieniano billing/IAM.
- 2026-10-17: mechanika testu dziala (2 notatki, digest, 1 czesc Telegram),
  ale jakosc NIEZALICZONA: model nie zwrocil grounding i opisal sobote jako
  dzien sesji ETF. Wyslano sprostowanie; artefakty 1, 2, 3 oznaczono `failed`,
  bez kasowania oryginalnej tresci ani historycznego statusu dostarczenia.
  Nie sa kontekstem kolejnych syntez. Fingerprinty calego portfela i watchlisty
  przed/po identyczne. Bot po tescie active. Bez kolejnych wywolan Gemini.
- 2026-10-17: poprawka po live tescie wymaga dodatnich queries/chunks z
  `last_response_metadata` adaptera; wynik bez tego jest blokowany przed
  zapisem i wysylka. Offline replay obu zachowanych odpowiedzi potwierdzil
  odrzucenie, 0 nowych wywolan AI. Prywatne checkpointy i ocena w
  `~/.local/state/eclipsis/manual-briefing/20261017T152433849534Z/`.
  Pelny generator narracji i context builder nadal sa stubami.
- 2026-10-17: operator wybral tylko `gemini-3.1-flash-lite` (primary) i
  `gemini-3.8-flash` (fallback na bledy); 3.5 Lite odrzucony ze wzgledu na
  jakosc. Billing 16 pazdziernika potwierdzil wszystkie tokeny, z mysleniem
  rozliczonym jako output. Search: 36 billing vs 30 w metadanych testow,
  niewyjasnione +6; lacznie z 15 pazdziernika 49 jednostek, Search koszt 0 PLN.
- 2026-10-17: wdrozono na Pi `gemini_usage_events`: metadane kazdej proby,
  daty UTC, model/version, status/HTTP/latency/request_id i nullable
  input/output/thinking/total/cached; bez tresci pytan/odpowiedzi/zapytan Search.
  Raport: `.venv/bin/python -m scripts.llm_usage_report --days 30`.
- 2026-10-17: lokalny budzet Search to rolling 30 dni, max 4000 (20% ponizej
  referencji 5000), wspolny dla modeli/procesow. Rezerwacja 32 przed wyslaniem;
  po sukcesie max(1, ceil(webSearchQueries * 1.2)); przy braku danych/bledzie
  zachowujemy rezerwe. To heurystyka, nie twardy limit billingu Google:
  fan-out pojedynczego wywolania moze przekroczyc rezerwe. Baza/budzet
  niedostepne blokuja wysylke bez fallbacku. `/quota` rozdziela ten budzet
  od Monitoring i UNKNOWN. Szczegoly: [LLM_ARCHITECTURE.md](LLM_ARCHITECTURE.md).
- 2026-10-17: systemd uzytkownika Pi ma drop-in `92-gemini-usage.conf`
  z dwoma modelami, bez cross-provider fallbacku, strict router false,
  budzet 4000/32. Istniejacy Search opt-in pozostaje true. Import baseline
  49 jednostek z CSV, key `billing-20261015-16`, snapshot 17 pazdziernika
  00:00 UTC: 59 ochronnych, pozostalo 3941. Brak dzisiejszych prob przed
  wdrozeniem. Smoke po restarcie potwierdzil ustawienia procesu, bot active,
  lokalny licznik nadal 0; bez nowych wywolan Gemini/wiadomosci testowych.
- 2026-10-16: dodano fundament trwałych briefingów: notatki per instrument,
  dzienne/tygodniowe digesty, snapshoty portfolio/watchlisty, wersjonowany JSON
  i ograniczony jawny kontekst poprzedniego raportu. Pipeline wywołuje
  dostarczony adapter per instrument i składa zapisane źródła bez AI.
  Bez wdrożenia na Pi, harmonogramu, integracji dostawcy ani wysyłki.
  Szczegóły i ograniczenia: [ARCHITECTURE.md](ARCHITECTURE.md).
- 2026-10-16: `/ask` otrzymal renderer bez lokalnego LLM: bezpieczny Telegram
  HTML, naglowki, pogrubienia, kursywa, listy, linki i kod; akapity oraz podzial
  dlugich wiadomosci z uwzglednieniem UTF-16. Prompt Gemini zawiera wskazowki
  czytelnego stylu. `/quota` bez zmiany trybu wysylki.
  Walidacja: 133 testy przeszly. Wyslano do prywatnej rozmowy operatora
  jedna wiadomosc HTML z historyczna odpowiedzia GOT PTTK, oznaczona jako
  test i tresc niezweryfikowana. Telegram przyjal wiadomosc; bez wywolan LLM,
  lokalny licznik przed/po 16/100. Bot po wdrozeniu active.
- 2026-10-16: poprawiono czytelnosc `/quota`: osobne sekcje, puste linie,
  punkty i wciete szczegoly kazdej serii, krotsze daty UTC i nazwy metryk
  bez wspolnego prefiksu. Bez zmian semantyki licznikow/UNKNOWN ani limitow.
  Walidacja: 66 testow Telegram; raport nadal dzielony na wiadomosci.
- 2026-10-16, 21:59-22:01 CEST: druga seria porownawcza, po dwa pytania
  na 3.8 Flash, 3.1 Pro Preview i 3 Flash Preview. Wszystkie 6 HTTP 200,
  bez retry/fallbacku; 14582 tokeny, 15 wyszukiwan. Search Monitoring 7 -> 13,
  lokalny licznik 10 -> 16/100. Raport porownuje teraz 6 modeli; dzisiejsza
  suma 13 udanych wywolan, 30 wyszukiwan, prognoza do uzgodnienia z billingiem
  13 historycznych + 30 = 43, nie wczesniejsze 28. Bot active, bez zmiany
  konfiguracji produkcyjnej. Szczegoly w raporcie porownania z 16 pazdziernika.
- 2026-10-16, 21:37-21:39 CEST: wykonano porownanie trzech modeli Gemini 3,
  po dwa pytania z Search; wszystkie 6 wywolan HTTP 200, bez retry/fallbacku.
  Razem 5988 tokenow i 13 webSearchQueries, Search Monitoring +6,
  licznik lokalny 4 -> 10/100. Najmniej tokenow w probce: 3.5 Flash-Lite.
  Raport i checklista jutrzejszego billingu:
  [GEMINI_MODEL_COMPARISON_2026-10-16.md](GEMINI_MODEL_COMPARISON_2026-10-16.md).
  Brak zmiany produkcyjnej listy modeli; bot przywrocony active.
- 2026-10-16, po testach: rezygnujemy z generacji 2 i jej dobowej puli Search.
  Usunieto dzienny Search tier z routera, ustawien i `/quota`; pozostaje
  miesieczna pula Gemini 3+ (strict nadal blokuje UNKNOWN). Lokalne 100 prob
  na dzien Pacific i dzienne okno telemetrii pozostaja niezalezne od generacji.
  Historyczne wyniki testow ponizej zachowano; nie sa aktualna polityka routingu.
- 2026-10-16, 21:10 CEST: wykonano jedno zapytanie Gemini 3.6 Flash z Search,
  bez retry/fallbacku, z billingowym punktem odniesienia operatora 13 jednostek
  Search free (wszystkie z 15 pazdziernika). HTTP 200; odpowiedz zawierala
  2 webSearchQueries, 3 groundingChunks, 5 groundingSupports. Tokeny:
  input 318, output 302, thinking 1470, total 2090. Lokalny licznik 3 -> 4/100
  (pierwsze trzy dzisiejsze proby to odrzucone modele 2.5, nie udane aski).
  Po 181 s Monitoring: Search +1, generation +1; runtime Search bez serii.
  Billingowego wyniku 15 nie potwierdzono: 13 + 2 to hipoteza do porownania
  po aktualizacji dashboardu, nie saldo zwrocone przez API. Eksport billingowy
  nie jest wlaczany, zgodnie z decyzja operatora. Bot ponownie active.
- 2026-10-16: operator wybral docelowo Gemini 2.5 jako pierwsza pule dobowa
  (reset Pacific), a Gemini 3 jako fallback z wlasnym limitem rolling 30 dni.
  Polityka nie jest wdrozona: pojedynczy test 2.5 z Search zwrocil HTTP 404
  "no longer available to new users", mimo HTTP 200 dla metadanych modelu.
  Wykonano dokladnie jedna probe, bez retry/fallbacku; lokalny licznik 0 -> 1/100.
  Brak odpowiedzi, usageMetadata i dowodu wykonania Search. Monitoring przed
  i 181 s po probie nie zwrocil dzisiejszych serii Search/generation/runtime.
  Bot zostal przywrocony i potwierdzony active; konfiguracja modeli bez zmian.
  Kolejne pojedyncze proby Flash-Lite (18:48 UTC) i Pro (18:52 UTC) takze
  zwrocily HTTP 404 "no longer available to new users", bez retry/fallbacku.
  Licznik lokalny wzrosl 1 -> 2 -> 3/100; brak usageMetadata i nowych serii
  Monitoring po 181 s. Wszystkie trzy sprawdzone warianty 2.5 sa zablokowane.
  Nastepny krok uzgodniony z operatorem: kontrolowany test Gemini 3,
  porownanie licznikow z quota dashboard i billing SKU (osobne jednostki
  oraz opoznienia publikacji). Samo models.get nie potwierdza generateContent.
- `/ask` korzysta z **Gemini Developer API**; modele z jednej listy
  `GEMINI_API_MODELS=gemini-3.1-flash-lite,gemini-3.8-flash`,
  iterowanej po kolei. Bez jawnie włączonego Google Search — odpowiedzi nie
  zawierają bieżących wiadomości. Selenium/Chromium pozostaje tylko jawnym,
  nieużywanym silnikiem `gemini_browser`.
- Formatowanie lokalnym LLM (Ollama/Bielik) jest **tymczasowo wyłączone**
  (`LOCAL_LLM_ENGINE=none`); bot wysyła surową odpowiedź Gemini.
- 2026-10-15: na polecenie operatora włączono Search na Pi przez prywatny
  drop-in użytkownika systemd `eclipsis-telegram.service.d/90-google-search.conf`
  (`Environment=GEMINI_API_GOOGLE_SEARCH=true`). Override dotyczy usługi:
  wpis `.env` nadal ma `false`, więc samodzielne uruchomienie CLI może się różnić.
  Nie włączano billing ani nie zmieniano uprawnień GCP. Router pozostał wyłączony,
  lokalny limit wynosi 100 prób HTTP/dzień Pacific.
- 2026-10-15, wieczorem: potwierdzono istniejące gcloud/ADC i dostęp Monitoring
  oraz Service Usage na Pi. Projekt dla usługi ustawiono prywatnym drop-inem
  `eclipsis-telegram.service.d/91-cloud-monitoring.conf`
  (`GEMINI_MONITORING_PROJECT_ID`); nie zapisano poświadczeń w repozytorium.
  Read-only Cloud Billing wykazało już istniejące `billingEnabled=true`.
  Nie należy mylić braku zmian billing przez agenta z projektem bez billing.
  Znalezione quota nie dowodzą pozostałego darmowego Search allowance:
  router pozostaje wyłączony, a jego tryb strict nadal blokuje UNKNOWN.
- Pierwszy interfejs: `/ask <pytanie>` w istniejącym bocie Telegram.
- Przykład: „Dlaczego kurs PKO BP spadał ostatni tydzień, co mówią rynki?”.
- Scheduler i pamięć rozmów pozostają poza zakresem; zapis artefaktów
  briefingów ma osobny fundament, bez integracji z `/ask`.
- Instalacja na Pi i testy live należą do operatora; agent nie może oznaczać
  ich jako ukończonych na podstawie samej dokumentacji lub mocków.

## Ukończone

- [x] Edytowalny plik promptow `config/prompts.toml`, odczyt bez restartu
  i walidacja bledow przed HTTP/budzetem; bez dodatkowego AI.
- [x] Reczna komenda Telegram `/daily`, bez harmonogramu; uprawnienia,
  osobne wiadomosci i raportowanie bledow przetestowane bez live AI.
- [x] Reczny briefing v2: zwykly tekst, osobny Telegram/status dla instrumentu,
  ostrzezenie zamiast blokady przy braku Search; test live wyslal 2 wiadomosci.
- [x] Reczny runner research -> notatki -> daily -> opcjonalny Telegram;
  walidacja i offline blokada niepotwierdzonego grounding. Pierwszy live test
  wykonany, ale NIE zaliczony jakosciowo; brak zgody na automatyzacje.
- [x] Trwaly rejestr tokenow i Search per proba/model/UTC, raport CLI i lokalny
  budzet Search 4000 w rolling 30 dni; wdrozony na Pi, bez gwarancji billingu.
- [x] Fundament `briefings`/`briefing_instruments`, DTO, repozytorium i pipeline
  notatki → daily → weekly; bez automatycznej generacji/wysyłki.
- [x] Istnieją API portfela/watchlisty, PostgreSQL i obsługa backupu OneDrive.
- [x] Istnieje bot: portfolio, watchlista, healthcheck, autoryzacja i potwierdzenia.
- [x] Istnieją DTO analityczne i stuby w `briefing/` — to nie działający LLM.
- [x] Zapisano funkcje, architekturę, plan, instrukcje agenta i poradniki setupu.
- [x] Dodano `services/llm/`: kontrakty, Gemini/consumer Copilot, Ollama/LM Studio,
  fabryki `.env`, fallback oraz strukturalne, redagowane logi komponentów.
- [x] Dodano `/ask` z autoryzacją, formatowaniem i dzieleniem odpowiedzi.
  Setup i rozszerzanie: [LLM_ARCHITECTURE.md](LLM_ARCHITECTURE.md).
- [x] Obsługa błędów `/ask`: typowane wyjątki, natychmiastowe powiadomienia
  Telegram, `bot_errors.log`, retry z backoffem, alert admina, health check,
  `/status`. Opis: [ERROR_HANDLING.md](ERROR_HANDLING.md).
- [x] Adapter Gemini API (`GeminiAPIWebSearchEngine`): lista modeli iterowana przy
  timeout/5xx/404/429, aktualna data w prompcie, opcjonalny Google Search
  (`GEMINI_API_GOOGLE_SEARCH`), błędy z komunikatem Google, 5xx jako przejściowe.
- [x] Dzienny limit zapytań do Gemini (`GEMINI_API_DAILY_LIMIT`, domyślnie 100):
  licznik w tabeli `api_usage`, sprawdzany przed każdym wywołaniem API; po
  przekroczeniu lub przy niedostępnej bazie pytanie nie trafia do Google.
  Dzień odnawia się o północy `America/Los_Angeles` (PST/PDT, z uwzględnieniem
  zmiany czasu), zgodnie z oknem RPD Google.
- [x] Read-only Cloud Monitoring reader i prywatne `/quota`: odkrywanie
  descriptorów, paginacja, typy próbek, freshness i wymiary. Search-tier router
  jest opt-in i strict; z powodu nieudowodnionego free allowance raportuje
  UNKNOWN i nie wysyła `/ask`. Bez testu live ani zmiany ustawień GCP.

Powyższy stan kodu sprawdzono w repozytorium; nie jest dowodem aktualnego
stanu usług ani odtworzenia backupu na Pi.

## W toku

- Przygotowanie instalacji Ollama przez operatora; brak potwierdzenia instalacji.

## Blokery i niewiadome

- 2026-10-13, gothampi, historyczny test konkretnego konta/modelów:
  `gemini-2.5-flash`/`-lite` → 404 („no longer available to new users”);
  Google Search → 429 na **każdym** testowanym modelu. To obserwacja konta z
  2026-10-13, nie potwierdzenie aktualnego globalnego limitu ani ceny.
- Ollama + `bielik-1.5b` na Pi przekroczyła timeout 120 s przy formatowaniu.
- Nie znamy modelu Pi, RAM, wolnego dysku ani rzeczywistej szybkości Llama 8B.
- Na Pi potwierdzono zgodność Chromium 154.0.8037.92 z ChromeDriver
  154.0.8037.92 oraz Selenium 4.51.0. Krótki prompt działa, a odpowiedź
  dwuzdaniowa zajęła 24,6 s. Timeout Gemini wynosi 90 s; dodano retry
  odczytu po rerenderze DOM. 2026-10-13: log live z hostowej usługi wykazał
  brak odpowiedzi/aktywnego generowania, ukryty link ServiceLogin i widoczny
  przycisk „Sign in”; detektor logowania rozszerzono na widoczne kontrolki.
- Gemini może wymagać logowania, zmienić DOM, odmówić researchu lub ograniczyć
  dostęp. Przed automatyzacją operator sprawdza aktualne warunki usługi.
- Nie potwierdzono Ollama, modelu ani endpointu `localhost:11434`.
- Implementacja może powstawać z mockami, ale test live zależy od obu setupów.

## Plan realizacji

Estymaty to orientacyjny czas pracy, bez pobierania modelu i diagnozy sprzętu.

### Faza 1 — infrastruktura i usługi

**1.1 Ollama + Llama 8B — operator, potem dopracowanie przez agenta; 1–2 h**

- [ ] Zainstalować Ollama według [OLLAMA_SETUP.md](OLLAMA_SETUP.md).
- [ ] Pobrać `llama3.1:8b`; sprawdzić RAM, dysk i czas odpowiedzi.
- [ ] Sprawdzić `/api/tags` i `/api/generate` prostym pytaniem.
- [ ] Zapisać wersję, model, datę testu i wynik poniżej.

**1.2 Chromium + Selenium — operator + agent; 30–60 min**

- [ ] Sprawdzić Chromium i dopasowany ChromeDriver na Pi.
- [ ] Zainstalować Selenium w środowisku Python, później przypiąć sprawdzoną
  wersję w zależnościach projektu po kontroli podatności.
- [ ] Przejść test GUI i inspekcję strony z [SELENIUM_SETUP.md](SELENIUM_SETUP.md).
- [ ] Ręcznie zalogować Gemini Free w dedykowanym profilu; sprawdzić źródła.

**1.3 Architektura usług — agent; 2–3 h**

- [ ] Utworzyć `services/gemini_service.py`: inicjalizacja GUI, wysłanie
  pytania, oczekiwanie na nową zakończoną odpowiedź, ekstrakcja tekstu.
- [ ] Utworzyć `services/local_llm_service.py`: `httpx`, `/api/generate`,
  `stream: false`, model, jawne instrukcje formatowania i walidacja wyniku.
- [ ] Ocenić istniejące DTO `briefing/schemas.py`; dodać tylko brakujące
  modele wejścia/wyjścia w `schemas.py`, bez dublowania kontraktów.
- [ ] Dodać konfigurowalne limity czasu, rozmiaru wejścia/wyjścia i kolejki,
  ograniczone retry błędów przejściowych, cleanup sterownika/klienta.
- [ ] Nie ponawiać wysłanego pytania w ciemno; oddzielić login/CAPTCHA,
  limit dostawcy, timeout, zmianę DOM, pustą odpowiedź i niedostępny model.
- [ ] Dodać testy z fake driverem i `httpx.MockTransport`, bez sieci/konta.

### Faza 2 — Telegram i test całości

**2.1 `/ask` — agent; 1–2 h**

- [ ] Rozszerzyć istniejący synchroniczny bot, bez zmiany biblioteki Telegram.
- [ ] Sprawdzić dozwolonego użytkownika i prywatny czat przed wywołaniem usług.
- [ ] Obsłużyć brak pytania, zajętość, timeout i bezpieczne komunikaty błędów.
- [ ] Wykonać Gemini → lokalny LLM poza pętlą pollingu, z ograniczoną kolejką.
- [ ] Wysyłać plain text, dzielić długie odpowiedzi zgodnie z limitem Telegram.
- [ ] Zachować działanie portfolio/watchlist/health i potwierdzeń zmian.

**2.2 End-to-end — operator + agent; około 1 h**

- [ ] Uruchomić testy regresyjne i nowe mockowane ścieżki `/ask`.
- [ ] W prywatnym Telegramie wysłać przykładowe pytanie o PKO BP.
- [ ] Sprawdzić świeżą odpowiedź Gemini i widoczne źródła/daty lub jawny ich brak.
- [ ] Sprawdzić lokalne streszczenie bez nowych faktów i dostarczenie do Telegram.
- [ ] Sprawdzić awarie obu usług, ponowne pytanie i niedozwolonego użytkownika.
- [ ] Zapisać wynik, czasy, wersje i ograniczenia w rejestrze weryfikacji.

### Faza 3 — daily brief (przyszłość)

- Scheduler APScheduler + ta sama ścieżka LLM.
- Minimalny kontekst portfela/watchlisty z kontrolą prywatności.
- Raporty i źródła zapisane w DB; integracja z kontraktami `briefing/`.
- To „Phase 2 / daily brief” w opisie funkcji, a trzecia faza realizacji
  po infrastrukturze i interaktywnym Telegramie.

## Rejestr weryfikacji

| Obszar | Wynik / dowód |
|---|---|
| Warianty daily | 2026-10-17, sandbox / Python 3.12: `python -m pytest -q` — 740 passed na SQLite; testy manual/telegram/storage/contracts — 191 passed. Mocki sprawdzaja wybrane zakresy, deduplikacje wielu pozycji, budzet tylko dla wyboru, blad brakujacego katalogu, brak retry oraz quota po sukcesie, bledzie generowania, argumentach i bledzie transportu. CLI preview na syntetycznej bazie w `/tmp` wybral 3 unikalne symbole z 2+2 wpisow, bez AI. Bez live Gemini/Telegrama; PostgreSQL i Pi nie testowano w tym przebiegu. |
| Quota po daily | 2026-10-17, Pi / Python 3.13: `tests/test_telegram_bot.py` - 74 passed; pelna regresja - 697 passed na SQLite. Mocki sprawdzaja kolejnosc instrumenty -> quota, raport po bledzie, brak quota przy odmowie dostepu/argumentach, dlugi raport bez obcinania i realny runner z odczytem nowego budzetu 34/4000 po dwoch mockowanych odpowiedziach. Bez live Gemini/Telegrama. |
| Plik promptow | 2026-10-17, Pi / Python 3.13: `tests/test_llm_services.py tests/test_briefing_manual.py tests/test_gemini_usage.py` - 125 passed; pelne `env OLLAMA_MODEL=llama3.1:8b .venv/bin/python -m pytest -q` - 696 passed na SQLite. Edycja i reload na tym samym obiekcie bez restartu, domyslna sciezka niezalezna od cwd, BOM, brak pliku/blad TOML/znacznikow nie wysylaja HTTP i nie zwiekszaja Search budget. Bez live Gemini, Ollamy i Telegrama. |
| Komenda `/daily` | 2026-10-17, Pi / Python 3.13: pelne `env OLLAMA_MODEL=llama3.1:8b .venv/bin/python -m pytest -q` - 686 passed na SQLite (nazwa Ollamy tylko dla starych mockowanych testow). `tests/test_telegram_bot.py -k daily` na dedykowanym PostgreSQL `eclipsis_daily_command_test` - 7 passed. Sprawdzono dostep, argumenty, jedna probe bez retry, liste `/start` i realny runner z mockowanymi Gemini/Telegramem, 2 notatki + digest `sent` oraz ostrzezenie Search. Bez nowych live wywolan Gemini/Telegrama. |
| Briefing v2 - testy | 2026-10-17, Pi / Python 3.13: pelne `env OLLAMA_MODEL=llama3.1:8b .venv/bin/python -m pytest -q` - 679 passed na SQLite (zmienna Ollamy tylko dla starych testow na mockach). Testy manual/storage/contracts/telegram_formatting na osobnej bazie `eclipsis_delivery_test` PostgreSQL - 76 passed. Pokryto mieszany Search, brak blokowania drugiego instrumentu, oddzielne wiadomosci i statusy, blad drugiej wysylki, dlugie notatki z ostrzezeniem oraz brak zmian pozycji. |
| Briefing v2 - live | 2026-10-17 16:27 UTC: 2 wywolania Lite, po 2 queries; 2 osobne wiadomosci Telegram, sent dla obu notatek i digestu, 2643 tokeny lacznie. Budzet ochronny 229/4000. Fingerprinty portfela/watchlisty bez zmian, bot active. Sprawdzono mechanike i metadane Search, nie niezalezna prawdziwosc faktow. |
| Tekst vs JSON - live | 2026-10-17, Pi: 2 HTTP 200, wspolny kontekst i parametry HTTP poza contents. Tekst 3 queries/12 chunks/10 supports; JSON grounding nieobecne w surowym payloadzie. 1866 input + 1362 output = 3228 tokenow, myslenie brak pola. Narzedzie Search wlaczone w obu requestach. Prywatne requesty/odpowiedzi/summary w `~/.local/state/eclipsis/search-comparison/20261017T160357Z/`. Bez zmian aplikacji i bez Telegrama; to diagnostyka formatu, nie zaliczony daily. |
| Reczny briefing - testy po poprawce | 2026-10-17, Raspberry Pi / Python 3.13: pelne `env OLLAMA_MODEL=llama3.1:8b .venv/bin/python -m pytest -q` - 677 passed (SQLite); testy `test_briefing_manual.py`, `test_briefing_storage.py`, `test_briefing_contracts.py` na osobnym PostgreSQL `eclipsis_briefing_test` - 71 passed. Zakres, deduplikacja, prywatnosc promptu, walidacja JSON/URL/ID, DST, brak retry, bezpieczny status dostarczenia i odrzucanie braku grounding. Nie sa to testy poprawnosci rynkowych faktow. |
| Reczny briefing - live | 2026-10-17 15:24:33-15:24:40 UTC: 2 HTTP 200, tokeny 2612 input / 1521 output / 4133 total, myslenie niezwrocone. 2 notatki i digest, 1 czesc Telegram, nastepnie 1 sprostowanie. Brak metadanych Search i blad sesji w sobote: jakosc failed; wszystkie 3 artefakty wykluczone z dalszych syntez. Dwa checkpointy odrzucone offline przez nowa bramke bez dodatkowego Gemini. Dane portfela/watchlisty bez zmian; polling przywrocony, bot active. |
| Telemetria i budzet Search | 2026-10-17, Raspberry Pi / Python 3.13: `env OLLAMA_MODEL=llama3.1:8b .venv/bin/python -m pytest -q` - 653 passed na izolowanym SQLite. Osobna baza PostgreSQL `eclipsis_usage_test`: testy `test_gemini_usage.py`, `test_llm_services.py`, `test_gemini_quota.py`, `test_telegram_bot.py` - 181 passed. Weryfikacja 8 rownoczesnych rezerwacji, granicy 30 dni, NULL, timeout/fallback, braku wysylki po blokadzie i baseline bez duplikacji. Pierwsza pelna regresja miala niezalezny blad modelu Ollamy odziedziczonego z prywatnego .env; jawna konfiguracja testowa usuwa ten wplyw bez zmiany produkcyjnego modelu. |
| Wdrozenie telemetrii Pi | 2026-10-17: addytywne utworzenie tabeli i idempotentny import 49 historycznych Search, 59/4000 jednostek ochronnych. Restart hostowej uslugi systemd; odczyt dozwolonych kluczy `/proc/<pid>/environ` potwierdzil dwa modele, Search true i limity 4000/32. Bot active, 0 prob Gemini dzis; brak wywolan Gemini i wysylki Telegram przez smoke. Brak zmian billing/IAM, portfela i harmonogramow. |
| Fundament briefingów | 2026-10-16, Python 3.12: `python -m pytest -q tests/test_briefing_storage.py tests/test_briefing_contracts.py` — 47 passed na SQLite i PostgreSQL 16; pełne `python -m pytest -q` — po 628 passed na SQLite i PostgreSQL 16 (dedykowana lokalna baza testowa). Zapis/odczyt historii, zakresy, kontekst, rollback i inicjalizacja istniejącej bazy; bez live AI/Telegram/Pi. |
| Smoke test briefingów | 2026-10-16, lokalny CLI / plik SQLite w `/tmp`: syntetyczny adapter per instrument → notatki → daily → weekly; commit i odczyt czterech rekordów w nowej sesji, jawny kompaktowy kontekst. CodeQL: 0 alertów; skan sekretów czysty. Automatyczny Code Review niedostępny (brak skonfigurowanego modelu); osobny read-only przegląd potwierdził zakresy/chronologię, doprecyzowano kontrakt stałych granic okien przy retry. Bez połączeń AI/Telegram. |
| Stan kodu | 2026-10-12: przegląd `telegram_bot.py`, `briefing/`, zależności i dokumentacji |
| Dokumentacja MVP | 2026-10-12: `git diff --check`, 27 lokalnych linków/kotwic, składnia 11 bloków Bash i skan sekretów — poprawne; testów live nie wykonywano |
| Ollama / model / API | Nie sprawdzono na Pi |
| Chromium / ChromeDriver / Selenium | 2026-10-13, gothampi: hostowa usługa systemd działa na commit `f25ffd3`; timeout 90 s. Log `/ask` z 06:23 UTC: stage `answer`, host Gemini, edytor widoczny, 0 odpowiedzi, 0 popupów, auth false. Inspekcja UI: ukryty anchor ServiceLogin i widoczny przycisk „Sign in”; lokalny detektor rozszerzono o etykiety widocznych przycisków. |
| Gemini Free / źródła / login | 2026-10-13: zwykłe krótkie/dwuzdaniowe odpowiedzi działają; research z profilu `Work` timeoutował, bo strona pokazywała „Sign in”. Nowa obsługa auth nie była jeszcze wdrożona na Pi; po pushu oczekiwany natychmiastowy `AuthenticationError`, bez retry. |
| `/ask` → Gemini → lokalny LLM → Telegram | 2026-10-13, gothampi, `WEB_SEARCH_ENGINE=gemini`: 404 dla `gemini-2.5-flash`; 503/timeout dla `gemini-3.8-flash`; `gemini-3.5-flash-lite` odpowiedział w 13 s, ale bez daty (błędna data 2024). Ollama `bielik-1.5b` timeout 120 s. |
| Gemini API — historyczne testy modeli konta | 2026-10-13, gothampi, bez Google Search: `3.5-flash-lite` 0,7 s, `3.1-flash-lite` 3,1 s, `3.5-flash` 3,5 s, `3.6-flash` 4,8 s, `flash-lite-latest` 6,3 s, `3-flash-preview` 20 s, `3.8-flash` 39 s; `3.7-flash` i `flash-latest` timeout 45 s; `2.5-*` 404. Z Google Search: 429 na wszystkich. To nie jest aktualna rekomendacja ani potwierdzenie dostępności; router wymaga ręcznego override modelu. |
| Testy usług / regresja | 2026-10-13: pytest bez `test_database_backup.py` (wymaga `fcntl`, Linux) — zaliczone na Windows |
| Limit Gemini — Pacific Time | 2026-10-15, Python 3.12 / SQLite: `python -m pytest -q` — 559 zaliczonych; testy północy PST/PDT, dni DST 23/25 h, kolejnych prób modeli i fail-closed. Bez wywołań live. |
| Monitoring / Search tier | 2026-10-15, Python 3.12: `pytest -q tests/test_gemini_quota.py tests/test_llm_services.py tests/test_telegram_bot.py` — 146 passed; pełne `pytest -q` — 584 passed. Read-only reader i strict router sprawdzone wyłącznie na mockach; darmowy pozostały allowance UNKNOWN, bez live GCP/paid calls i bez testu na Pi. |
| Live Search / Nikkei 225 | 2026-10-15, gothampi, 22:31:38–22:32:01 CEST: za zgodą operatora symulowane wejście do rzeczywistego `handle_message`, rzeczywiste Gemini API i wysyłka Telegram (2 części); nie testowano odbioru komendy przez polling. Pytanie: dlaczego Nikkei 225 spada w ostatnim tygodniu, weryfikacja ostatnich 7 dni i źródeł. `gemini-3.6-flash`: HTTP 200, ok. 22,65 s, bez 4xx/429/403, bez fallbacku. Metadane: 4 queries, 20 grounding chunks, 33 supports; input 277, output 1851, thinking 1981, total 4109 tokenów. Licznik PostgreSQL: 0/100 → 1/100. Pełna odpowiedź wysłana operatorowi w Telegramie; twierdzeń rynkowych nie weryfikowano niezależnie. Cloud Monitoring `unconfigured`, rzeczywiste limity konta i darmowy Search allowance UNKNOWN. |
| Telemetria odpowiedzi / lokalne zabezpieczenia | 2026-10-15, Windows / Python 3.12.10: `python -m pytest -q tests/test_llm_services.py tests/test_gemini_quota.py` — 85 passed. Mocki sprawdzają status HTTP, zachowanie liczników tokenów po redakcji, brak/niepoprawne metadane, limit przed HTTP, błędy bazy fail-closed, liczenie fallbacków i strict router. Nie wyczerpywano produkcyjnego limitu 100 ani limitów Google. |
| Live curl / quota discovery | 2026-10-15, gothampi, ok. 23:11–23:14 CEST: ADC-authenticated curl do Monitoring metricDescriptors/timeSeries, Service Usage consumerQuotaMetrics (FULL) i Cloud Billing getBillingInfo — HTTP 200. Odkryto 146 descriptorów Gemini i 86 quota metrics; brak miesięcznej metryki pozostałego Search allowance. Search `limit` dla `gemini-3` = 9223372036854775807; Service Usage odpowiada `-1`, jednostka dzienna. Search usage = 3 próbki po 1, a nie liczba zapytań wyszukiwarki; starszy probe Nikkei miał 4 queries na 1 przyrost. Dzienne limity free/paid i free-tier generation opisano w [LLM_ARCHITECTURE.md](LLM_ARCHITECTURE.md). Bez nowego wywołania generowania Gemini i bez zmian billing/quota/IAM. |
| Naprawa readera i live `/quota` | 2026-10-15, commit kodu `760b7de`: odtworzono live `Cloud Monitoring request budget exceeded` (10 requestów, raport odrzucony). Przyczyna: filtr substring dobierał `generate_requests_per_model_per_day_internal/usage`. Po dokładnej selekcji dwóch obsługiwanych rodzin na Pi: status `ok`, 9 HTTP requests, 8 obserwacji; najnowsza próbka miała 487 s. `/quota` przez handler wysłano rzeczywiście do Telegrama (2489 znaków), z nazwami okien i informacją o pominięciu 2 obserwacji; nie testowano odbioru komendy przez polling. Licznik lokalny przed/po = 3/100; strict router zweryfikowany jako blocked/UNKNOWN. |
| Regresja po odkryciu live | 2026-10-15, Windows / Python 3.12.10: `python -m pytest -q tests/test_gemini_quota.py tests/test_telegram_bot.py tests/test_llm_services.py` — 156 passed. Nowy test z realnym zestawem nazw descriptorów najpierw odtworzył błąd budżetu; po poprawce sprawdza 9 requestów i odrzucenie metryk internal/File Search. Testy `/quota` zachowują całe raporty >3900 znaków i jawne okna próbek. |
| Search discovery: konkretne timeSeries | 2026-10-15, gothampi, 23:36 CEST: osobne filtry descriptorów `has_substring("search")` i `has_substring("grounding")`; spośród 236 wyników z różnych usług 9 należy do Gemini (3 Search, 6 Maps). Odczyt wszystkich 9 metryk oraz 3 ogólnych metryk serviceruntime ograniczonych do Gemini: 14 HTTP 200. Search DELTA: trzy przyrosty po 1; limit: 9223372036854775807; exceeded: brak serii. Runtime Search ma dwa widoki tych samych przyrostów (projekt i projekt/użytkownik), nie sumować. Runtime free-tier ma jedynie historyczne próbki limitu z 13.10, bez zwróconego usage; Maps i allocation usage bez serii. Najnowszy Search usage z 23:10–23:11 ma ok. 26 min, jest poza freshness 900 s. Dokładne nazwy, etykiety i czasy w [LLM_ARCHITECTURE.md](LLM_ARCHITECTURE.md). Bez zmian kodu/konfiguracji i bez nowych zapytań generowania; bot aktywny. |
| Kontrolowany test Search przed/po | 2026-10-15, gothampi: bot wstrzymany, 65 s wyciszenia, baseline Monitoring, jedno `gemini-3.6-flash:generateContent` z Search, bez retry/fallbacku. Start 23:44:51.982, koniec 23:45:07.779 CEST; HTTP 200, 3 różne niepuste `webSearchQueries`, tokeny input/output/thinking/total = 502/630/2181/3313, lokalny licznik 3/100 → 4/100. Pierwszy odczyt 23:46:38.903: nowa próbka Search DELTA = 1 oraz generation DELTA = 1. Potwierdzenie 23:48:50.368 (222,7 s po zakończeniu): nadal wyłącznie Search +1, licznik 4. Bot przywrócony i aktywny; bez dodatkowego generowania przy potwierdzeniu. Wynik potwierdza różnicę między metryką quota a liczbą zapytań w metadanych (1 ≠ 3), nie jest dowodem kwoty faktury ani salda darmowej puli. Bez zmian kodu/konfiguracji; szczegóły w [LLM_ARCHITECTURE.md](LLM_ARCHITECTURE.md). |

## Następne kroki

1. Reczny v2 wyslal osobne wiadomosci z potwierdzonym Search; ocenic tresc,
   zrodla i uzytecznosc raportow. Pozostaje ograniczenie jednej pozycji portfolio
  i jednej watchlisty. Dostepna komenda `/daily`, brak schedulera. Brak Search ma byc
   ostrzezeniem, nie blokada. Nie wnioskowac o zerowym koszcie z braku metadanych
   i nie uruchamiac automatycznych ponowien ani harmonogramu bez uzgodnienia.
2. ADC/project/read permissions i `/quota` zweryfikowano live na Pi. Monitorować
   freshness próbek; brak/stare dane nie oznaczają zera ani pozostałego limitu.
3. Przed dalszym live Search operator sam weryfikuje aktualne ceny, pulę,
   jednostkę, modele i możliwość naliczenia kosztów. Agent nie włącza billing.
4. Router pozostaje strict/UNKNOWN i blokuje `/ask` z routerem włączonym, dopóki
   wiarygodny pomiar wolnego allowance nie będzie dostępny.
5. Bezpieczny rollback: wyłączyć router i Google Search; na Pi usunąć override
   `90-google-search.conf`, wykonać `systemctl --user daemon-reload` oraz
   `systemctl --user restart eclipsis-telegram`. Samo `.env=false` nie nadpisuje
   zmiennej ustawionej przez systemd.
6. Live Search i `/quota` przez handler potwierdzono powyżej. Pełny test odebrania
   komendy Telegram przez polling oraz pozostałe darmowe saldo Search nadal
   wymagają weryfikacji. Nie wyliczać `5000 - SearchRequestUsage`: jednostka
   metryki nie jest dowiedziona jako billing queries, a rolling 30d nie jest
   miesiącem rozliczeniowym.
  Od 17 pazdziernika trwale metadane sa w `gemini_usage_events`, niezaleznie
  od rotowanych logow komponentowych (opis w [LOGGING.md](LOGGING.md)).

## Przekazanie następnej sesji

### Historyczny handoff (nieaktualny)

Poniższe zadanie zostało wykonane. Stare założenia o modelach i wartościach
Search allowance nie są potwierdzone i nie mogą być użyte jako konfiguracja.

Zadanie: dodać wspierany adapter Gemini API dla `/ask`, aby usunąć zależność od
logowania Google w Chromium. Zaczynaj od `services/llm/base.py`,
`services/llm/factory.py`, `services/llm/gemini_service.py`,
`services/llm/ollama_service.py`, `telegram_bot.py` i
`tests/test_llm_services.py`.

- Dodaj osobny silnik, np. `gemini_api`, bez zmiany znaczenia istniejącego
  `gemini` (Selenium), i użyj już obecnego `httpx`/`httpx.MockTransport`.
- Klucz nazwij `GEMINI_API_KEY`; dodaj tylko pusty wpis do `.env.example`.
  Nie wklejaj klucza do promptu, kodu, testów, logów ani repozytorium. Operator
  zapisuje go wyłącznie w `.env` na Pi z uprawnieniami `0600`.
- Historyczny pomysł `gemini-2.5-flash` i dawna wartość 500 grounding requests/day
  nie zostały potwierdzone dla aktualnej oferty ani konta; nie ustawiaj ich jako
  modelu/limitu. Sprawdź aktualne oficjalne źródła przed decyzją operatora.
- Nie podpinaj billing, nie włączaj Prepay/Postpay ani paid-tier projektu.
  Ten agent nie włącza Search ani billing.
- Zwracaj cytowania/source URLs z odpowiedzi groundingowej, zachowaj kontrakt
  `WebSearchEngine` i fallback. Ollama ma nadal tylko formatować surowy wynik.
- Dodaj testy `MockTransport`: sukces z cytowaniami, brak klucza, 401/403,
  429, timeout, niepoprawne/puste odpowiedzi. Bez testów live w CI.
- Przed wysłaniem danych operator sprawdza aktualne warunki prywatności; nie
  wysyłaj danych portfela ani innych poufnych informacji.

Dokumentacja do sprawdzenia przy pracy:
[Gemini API pricing](https://ai.google.dev/gemini-api/docs/pricing),
[Google Search grounding](https://ai.google.dev/gemini-api/docs/google-search),
[billing tiers](https://ai.google.dev/gemini-api/docs/billing).
Linki są punktami startowymi do weryfikacji; stan stron i oferty mógł się zmienić.
Nie deklaruj live `/ask` ani darmowego allowance jako działających bez testu
operatora na Pi i jednoznacznych oficjalnych danych.
