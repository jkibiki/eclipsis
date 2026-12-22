# Interfejs Telegram

> **Założenie produktowe:** Telegram jest głównym interfejsem Eclipsis. Nie planujemy dashboardu WWW ani e-maila w MVP.

## Zaimplementowany Telegram MVP

Bot działa jako osobny proces z długim pollingiem Telegram Bot API. Nie używa webhooków; odczytuje dane i zmienia watchlistę oraz portfel wyłącznie przez HTTP backendu Eclipsis. `/ask` korzysta z wymiennych usług web search i lokalnego LLM.

Wszystkie operacje i odczyty portfela w Telegramie korzystają z append-only
`portfolio_ledger_events`; legacy `portfolios`/`transactions` nie są źródłem
tych raportów ani komend. Nowe BUY/SELL wymagają ceny transakcyjnej i waluty;
data domyślnie jest bieżąca, a dla sprzedaży można podać datę. Broker i typ
rachunku są dziedziczone tylko z jednoznacznej
aktywnej pozycji, a dla nowej lub niejednoznacznej pozycji bot poprosi o
`BROKER STANDARD|IKE`. „Zmień ilość” dopisuje BUY/SELL różnicy, nie edytuje
historii. „Usuń/zdejmij z portfela” wymaga ceny sprzedaży i dopisuje SELL;
nie wykonuje kasowania pozycji.

Przy starcie pollera bot rejestruje menu komend przez `setMyCommands`; błąd
konfiguracji menu nie zatrzymuje pollingu. Telegram pokazuje nazwy komend po
wpisaniu `/`, a `/start` wypisuje je po jednej wierszowej pozycji. Nazwy menu
używają wyłącznie liter, cyfr i podkreślników. Dla raportów dostępne są
`/results_ledger`, `/results_365` i `/results_yearly`; dotychczasowe warianty
z myślnikami nadal działają jako aliasy wpisywane ręcznie.

W menu widoczne są tylko `/quota`, `/portfolio`, `/fx`, `/exposure`,
`/results_ledger`, `/results_365`, `/results_yearly`, `/daily` i
`/refresh_prices`. Pozostałe obsługiwane komendy/endpointy nie są usunięte;
można je nadal wpisać ręcznie.

Obsługiwane komendy:

| Komenda | Działanie |
|---|---|
| `/start` | Powitanie i lista komend widocznych w menu |
| `/health` | Sprawdzenie endpointu backendu `/health` |
| `/portfolio` | Aktywne pozycje z ledgeru: broker/rachunek, ilość, koszt bazowy FIFO w PLN i ostatnia cena; puste portfolio jest jawne |
| `/results_ledger` (`/results-ledger`) | `TOTAL` pokazuje od pierwszego dnia nadal aktywnego lotu dekompozycję C/FX/T w PLN, niezależną od okna 20 tygodni, bez dywidend, opłat i PIT. Pod nim `DIV` / `netto` pokazuje w kolumnie T sumę zapisanych dywidend netto nadal aktywnych pozycji (symbol + broker + rachunek), po podatkach i opłatach z ledgera; dalej tygodnie BUY/SELL liczą zmianę ceny/FX podczas posiadania jednostek; przepływ kapitału nie jest zyskiem |
| `/results_365` (`/results-365`) | Wynik kwotowy i XIRR za ostatnie 365 dni; wartość otwartych pozycji oraz BUY/SELL w PLN; nie wymaga osobnego rejestru wpłat ani gotówki |
| `/results_yearly` (`/results-yearly`) | Tabela roczna/YTD i `ALL`, najnowszy rok pierwszy: portfel, wpłaty/wypłaty, dochód i PIT od 1000 PLN skrócone do najbliższego tysiąca (`k`); wynik, XIRR; łączna suma kosztów pod tabelą |
| `/watchlist` | Odczyt `/watchlist` ze statusem cen; pusta watchlista jest jawnie zgłaszana |
| `/watch SYMBOL` | Propozycja dodania symbolu do watchlisty |
| `/unwatch SYMBOL` | Propozycja usunięcia symbolu z watchlisty |
| `/ask PYTANIE` | Web search → lokalne formatowanie, bez zmian portfela; błędy są natychmiast zgłaszane ([ERROR_HANDLING.md](ERROR_HANDLING.md)) |
| `/daily [portfolio\|watchlist\|SYMBOL]` | Reczny briefing obu list, wybranej listy lub jednego symbolu z tych list: osobna wiadomosc na instrument, ostrzezenie przy braku Search, na koniec raport `/quota`; bez harmonogramu i automatycznego retry |
| `/weekly [portfolio\|watchlist\|SYMBOL]` | Ręczny raport per instrument za bieżący tydzień do chwili uruchomienia oraz wydarzenia nadchodzącego tygodnia; bez harmonogramu i automatycznego retry |
| `/status` | Liczba błędów w ostatniej godzinie, ostatnie błędy i wynik health checku |
| `/quota` | Polski raport Status limitów: Search, Gemini, tabela wywołań według celu i konfiguracja; bez monitoringu oraz importów billingowych |
| `/fx` | Najpierw odświeża ceny, potem wpływ FX w zwartej tabeli monospace: nazwa instrumentu, zmiana (`Δ`), efekt ceny (`C`) i waluty (`FX`); okres = dwa ostatnie dni notowania; PLN na końcu |
| `/exposure` | Ekspozycja walutowa w tabeli monospace jak `/fx`: data stanu, suma i łączny wynik vs koszt nabycia (PLN + %), nazwy (bez tickerów), wartość i udział; PLN na końcu |

Stary skrócony raport `/results` nie jest udostępniany przez Telegram. Ogólne
polecenia „wyniki” i „wynik tygodnia” kierują do ledgerowego `/results-ledger`.
Alias `/results-ledger` nadal działa; stary endpoint HTTP `/portfolio/results`
pozostaje wyłącznie dla kompatybilności i nie jest wywoływany przez Telegram.

Czasy prezentowane użytkownikowi (notowania, pobrania, błędy, status) są w
Europe/Warsaw (CET/CEST). W bazie znaczniki czasu pozostają UTC (naive).

Bot akceptuje wyłącznie `TELEGRAM_ALLOWED_USER_ID` i odpowiada z danymi tylko w prywatnej rozmowie. Pozostałe identyfikatory otrzymują odmowę. W razie niedostępności backendu bot zwraca komunikat błędu zamiast potwierdzać sukces. Bot nie zapisuje tokena w logach.

### Import wyciągu XTB

Autoryzowany użytkownik może wysłać do prywatnego czatu jako dokument plik XLSX
o nazwie `IKE_…xlsx` lub `PLN_…xlsx` (do 20 MB). Bot analizuje wyłącznie arkusz
`Cash Operations` i przygotowuje podgląd zakupów, sprzedaży i dywidend.
Wpłaty, wypłaty i inne nieobsługiwane przepływy są pomijane. Zapis następuje
dopiero po kliknięciu „Zatwierdź”; „Anuluj” niczego nie zapisuje.

Import pomija zdarzenia z tym samym identyfikatorem XTB z poprzednich plików
oraz transakcje BUY/SELL już ręcznie wpisane do ledgeru (zgodność typu, symbolu,
brokera, rachunku, daty, ilości i ceny). Zapis całej partii jest atomowy, więc
można ponownie wysłać plik po niepewnym wyniku; już zapisane zdarzenia zostaną
pominięte.

XTB podaje kwotę wypłaty dywidendy netto w PLN, a potrącony podatek jako osobną
operację. Import zapisuje więc brutto jako sumę wypłaty i potrącenia, podatek
oddzielnie, a walutę zdarzenia jako PLN. Zachowuje to przepływ netto w ledgerze,
ale nie przechowuje oryginalnej waluty ani kursu walutowego samej dywidendy.

Raport `/quota` ma nagłówek `📊 Status limitów` i polskie sekcje z ikonami:

- Search obejmuje ostatnie 30 dni: wykorzystano, pozostało, zapytania
  z metadanych Gemini, szacowane jednostki i rezerwę na próbę.
  Wykorzystano = zapytania wykazane w metadanych + szacunki. Przy braku danych
  szacunek to liczba takich wywołań pomnożona przez bieżący faktor
  (`GEMINI_SEARCH_RESERVATION`, domyślnie 3). Znanych zapytań nie mnożymy.
  Przy błędzie z częściowymi danymi szacujemy tylko brak do rezerwy,
  bez podwójnego liczenia. Niewysłana próba zwalnia rezerwę.
- Importy billingowe nie wpływają na wykorzystanie, pozostały limit,
  kontrolę budżetu ani domyślne raporty CLI. Historyczne wpisy pozostają
  w bazie jako archiwum. Operator przekazuje billing do Copilota okresowo,
  wyłącznie do porównań, bez automatycznego doliczania do zużycia.
- Gemini pokazuje dzienny licznik prób API, limit, dzień według czasu Pacific
  i model główny. Ten licznik jest niezależny od okna 30 dni Search.
- Tabela wywołań według celu obejmuje 30 dni; kolumny API, Search i Szacowane.
  API oznacza potwierdzone wysłanie żądania, nie liczbę wyszukiwań Google.
  Cele są tłumaczone: Pytania, Briefingi, Mapowanie, Historyczne. Escapowane
  HTML `<pre>` zachowuje wyrównanie kolumn w Telegramie.
- Konfiguracja pokazuje Router i Google Search jako ON/OFF. Raport nie
  tworzy ani nie odpytuje Cloud Monitoring i nie pokazuje tej sekcji.
  Brak danych rejestru oznaczamy jako niedostępne, nie zero. Historycznie
  nieznany status wysłania API jest zgłaszany w dodatkowej sekcji Uwagi.

Ręczne raporty uruchamiają się komendami `/daily` i `/weekly` w prywatnej
rozmowie uprawnionego użytkownika. Bez argumentu obejmują portfolio i
watchlistę; argument `portfolio`, `watchlist` lub `SYMBOL` ogranicza zakres.
`/daily` obejmuje wczoraj w Europe/Warsaw od północy oraz dziś do `as_of`,
rozdzielając ustalenia obu dni i wskazując ostatnią dostępną sesję.
`/weekly` obejmuje bieżący tydzień ISO od poniedziałku do `as_of` oraz szuka
potwierdzonych i niepewnych wydarzeń kolejnego tygodnia, w tym wyników i
earnings calls. Przeznaczony jest do ręcznego uruchomienia w niedzielę;
automatycznego schedulera nie ma.

Dla ETF język researchu wybiera ISIN: prefiks `PL` oznacza prompt po polsku;
pozostałe lub brakujące ISIN oznaczają research po angielsku i końcową syntezę
po polsku. Dla instrumentów innych niż ETF pozostaje prompt polski. W każdym
trybie jest jedno wywołanie Search na instrument, bez retry, fallbacku ani
drugiego tłumaczenia LLM.

Zakres wybiera się w komendzie, a nazwy i symbole
nie rozróżniają wielkości liter. `/daily SYMBOL` lub `/weekly SYMBOL`
wybiera dokładnie jeden symbol z tych list.
Nie ma limitu jednej pozycji na liste. Wspolne symbole sa deduplikowane.
Pusty wybrany zakres, nieznany symbol lub brak metadanych katalogu daje jawny
blad przed research. Symbol tylko w katalogu trzeba najpierw dodac do portfolio
lub watchlisty; bot nie dopisuje go automatycznie ani nie zgaduje metadanych.
Nadal dostepny jest CLI na Pi:
`python -m scripts.run_manual_briefing --execute --send-telegram`.
Oba wejscia wymagaja Search opt-in i korzystaja z tego samego runnera.
Kazde wywolanie to nowy, potencjalnie platny przebieg, nie odczyt starego raportu.
Nie ma schedulera ani automatycznych ponowien. Obsluga jest synchroniczna,
jak `/ask`: podczas generowania pozostale komendy czekaja.
Po wiadomosciach instrumentow bot automatycznie wysyla ten sam raport co
`/quota`, zwyklym tekstem i z podzialem przy przekroczeniu limitu dlugosci.
Raport jest odczytywany dopiero po briefingu, wiec lokalne liczniki obejmuja
nowe proby. Po zgloszonym bledzie generowania quota rowniez jest wysylane;
po blednych argumentach i bledzie transportu rowniez probujemy wyslac quota,
bez ponawiania researchu ani dostarczenia briefingu. Awaria Telegrama moze
uniemozliwic dostarczenie quota. Odmowa dostepu nie uruchamia briefingu ani quota.
Od wersji v2 kazdy instrument dostaje osobna wiadomosc, bez laczenia roznych
instrumentow. Brak potwierdzenia Search daje widoczne ostrzezenie zamiast
blokady pozostalych notatek. Bardzo dluga notatka moze miec kontynuacje
z symbolem instrumentu i powtorzonym ostrzezeniem. Generowanie i formatowanie
nie korzysta z Ollamy/Bielika. [Szczegoly](DAILY_BRIEF_CONTRACT.md).

### Konfiguracja i uruchomienie na Raspberry Pi

1. Skopiuj `.env.example` do `.env`.
2. Ustaw `TELEGRAM_BOT_TOKEN` z BotFather i `TELEGRAM_ALLOWED_USER_ID` na numeryczny Telegram user ID, któremu wolno czytać dane i zatwierdzać zmiany watchlisty.
3. Uruchom API i bazę w Compose:

   ```sh
   docker compose up -d --build
   ```

Poller Telegrama działa jako hostowa usługa `systemd --user`, nie w kontenerze. Dzięki temu Selenium widzi sesję GUI oraz profil Chromium `Work`. Workflow deployu instaluje zależności do `.venv`, zatrzymuje stary kontener `telegram`, wdraża API/bazę bez profilu i restartuje `eclipsis-telegram.service` po healthcheckach. Menedżer użytkownika musi mieć `DISPLAY` lub `WAYLAND_DISPLAY`.

Nie uruchamiaj `docker compose --profile telegram up` na Pi: kontener nie ma hostowego ChromeDrivera, profilu `Work` ani sesji pulpitu. Status usługi sprawdzisz przez `systemctl --user status eclipsis-telegram.service`, a logi przez `journalctl --user -u eclipsis-telegram.service`.

Lokalny proces można uruchomić po zainstalowaniu `requirements.txt` i ustawieniu tych samych envów, z `BACKEND_BASE_URL=http://127.0.0.1:8000`:

```sh
python telegram_bot.py
```

Nigdy nie commituj `.env` ani nie wklejaj tokena do issue/PR. Jeśli token został ujawniony, unieważnij go przez BotFather i skonfiguruj nowy token wyłącznie lokalnie.

GUI MVP `/ask` uruchamiaj na hoście Pi z dedykowanym profilem Chromium, nie
w standardowym kontenerze Telegram (nie zawiera Chromium ani konfiguracji GUI).
Setup, konfiguracja silników, fallback i logi:
[LLM_ARCHITECTURE.md](LLM_ARCHITECTURE.md). Jedno pytanie jest przetwarzane
synchronicznie; w tym czasie inne komendy czekają.

### Potwierdzenia watchlisty

- `/watch vwce.de` normalizuje symbol do `VWCE.DE`; obsługiwane są też np. `EUR/PLN`. Brak lub błędny argument pokazuje sposób użycia.
- Bot sprawdza bieżącą watchlistę i pokazuje przyciski **Zatwierdź / Anuluj**. Dopiero zatwierdzenie wywołuje `POST /watchlist` lub `DELETE /watchlist/{symbol}`; anulowanie nic nie zmienia.
- Jedna propozycja jest przechowywana w pamięci procesu przez **5 minut**. Nowa poprawna propozycja zastępuje poprzednią. Restart bota unieważnia wszystkie propozycje.
- Potwierdzenie jest związane z losowym identyfikatorem, właścicielem i prywatnym czatem. Powtórne, wygasłe, zastąpione lub nieprawidłowe callbacki nie zapisują danych. Stare przyciski mogą pozostać widoczne, ale są nieaktywne po stronie bota.
- Bot ponownie sprawdza watchlistę przed zapisem. Duplikat, brak wpisu i błędy backendu są jawne. Każdy callback zużywa propozycję przed próbą zapisu, również przy błędzie. Przy niepewnym wyniku (np. timeout) sprawdź `/watchlist` przed nową próbą; bot nie ponawia mutacji automatycznie.
- `/watch` korzysta z tego samego mapowania co dodawanie do portfela: znany instrument jest wybierany z katalogu, a nieznany wyszukiwany przez Google Search. Bot pokazuje kandydata i po zatwierdzeniu najpierw rejestruje go przez `POST /instruments`, a dopiero potem dodaje do watchlisty. Błąd rejestracji blokuje dodanie; anulowanie nic nie zapisuje. Zarejestrowany instrument nadal może nie mieć aktualnej ceny.
- Zmiana nie uzupełnia automatycznie starszych wpisów watchlisty bez katalogu. Bezpośredni `POST /watchlist`, podobnie jak `POST /portfolio`, pozostaje niskopoziomowym API bez wyszukiwania i rejestracji instrumentu.

### Polecenia naturalnym językiem (zaimplementowany MVP)

#### Aliasy komend raportowych

Przed interpretatorem intencji bot dopasowuje całe frazy do komend odczytu,
bez modelu i bez zmian portfela lub watchlisty. Wielkość liter, polskie znaki,
nadmiarowe odstępy i końcowe `.!?` nie mają znaczenia.

| Przykłady | Komenda |
|---|---|
| `podaj mi daily`, `podaj raport dzienny`, `podaj ma raport dzienny`, `raport dzieny` | `/daily` (obie listy) |
| `pokaz raport watchlisty` | `/daily watchlist` |
| `pokaż raport portfela` | `/daily portfolio` |
| `raport portfela i watchlisty`, `daily obu list` | `/daily` (obie listy) |
| `pokaż wpływ kursu`, `poka wpływ kursu`, `walut`, `wpływ walut`, `fx` | `/fx` |
| `pokaż mi portfel dziś`, `pokaż pozycje` | `/exposure` |
| `wyniki ledgera`, `wyniki z ledgera`, `wyniki inwestycji z ledgera` | `/results-ledger` |
| `wynik za 365 dni` | `/results-365` |
| `wyniki roczne` | `/results-yearly` |
| `pokaz uzycie`, `pokaz limity`, `ile zostało limitu` | `/quota` |

Jednoznaczna reguła: frazy „portfel dziś” i „pozycje” oznaczają raport
ekspozycji, nie listę portfela. Do listy pozycji nadal służy `/portfolio`.
`/daily` uruchamia ten sam nowy briefing co komenda slash, może zużywać
limit Search/Gemini i na końcu wysyła quota. Aliasy zachowują kontrolę dostępu.
Komendy slash mają pierwszeństwo; nowe aliasy nie interpretują ich argumentów.
Dotychczasowe frazy raportów FX/ekspozycji w `/ask` pozostają obsługiwane.
Rozwiązanie aliasu zapisuje zdarzenie `nl_alias` z dopasowaną, znormalizowaną
frazą i komendą; niedopasowane wiadomości nie są logowane w tym zdarzeniu.

Biblioteka dokładnych aliasów jest w `config/aliases.toml`; dopuszcza wyłącznie
komendy raportowe/odczytowe z jawnej allowlisty. Zmiana pliku wymaga restartu
bota. Obsługiwane są też „Raport fx”, „Zrob mi daily”, „Quota” i prefiksy
„zrób” / „wygeneruj”. Dopasowanie nadal obejmuje całą frazę, nie jej fragment.

`python -m scripts.suggest_aliases --min-occurrences 2` odczytuje do 10000
ostatnich zdarzeń routingu z `logs` i wypisuje propozycje TOML do przeglądu.
Wymaga co najmniej dwóch różnych ID zapytań i zgodnych decyzji odczytowych
o confidence >= 0.95; pomija konflikty, sekrety, mutacje, negacje, istniejące
aliasy oraz metody z argumentami (np. `daily.run`). Nie zapisuje do bazy ani
nie aktywuje aliasów. Propozycje zatwierdza się przez przegląd/test/commit,
nie przez bezwarunkowe uczenie na odpowiedziach modelu.

Pozostałe wiadomości bez `/` trafiają do interpretera wszystkich obsługiwanych
intencji. Zachowane regexy zapisów mają pierwszeństwo przed modelem.
Komendy slash zachowują dotychczasowe znaczenie; `/portfolio` nadal tylko
wyświetla portfel. Wiadomość bez dopasowanego aliasu trafia do interpretatora,
także gdy zaczyna się od słowa `portfolio` lub `health`; samo `quota` jest aliasem.

| Metoda kanoniczna | Routing | Potwierdzenie |
|---|---|---|
| `quota.get`, `fx.impact`, `currency.exposure` | `/quota`, `/fx`, `/exposure` | Nie |
| `portfolio.list`, `watchlist.list` | `/portfolio`, `/watchlist` | Nie |
| `daily.run` | `/daily [portfolio\|watchlist\|SYMBOL]` | Nie (nowy briefing zużywa limity) |
| `ask.query` | `/ask` z oryginalnym pytaniem użytkownika | Nie |
| `watchlist.add`, `watchlist.remove`, `portfolio.add`, `portfolio.remove` | Plan → rozpoznanie instrumentu → walidacja → confirm/cancel | Tak |
| `clarify.request` | Pytanie doprecyzowujące | Bez wykonania |

Odczyty i pytania korzystają z tych samych handlerów, formatowania i obsługi
błędów co komendy slash, również gdy magazyn potwierdzeń jest niedostępny.
Pytania otwarte i research bez slash są mapowane na `ask.query`; nierozpoznana
lub niejednoznaczna intencja wymaga doprecyzowania, nie automatycznego researchu.
`/ask` nie zapisuje zmian. Rozpoznane polecenia zarządzania listami wysłane
przez `/ask` są odrzucane bez wywołania modelu, z prośbą o wiadomość bez `/ask`.

#### Kontrakt decyzji i policy

`services/telegram_actions.py` definiuje `IntentDecision`:

```json
{
  "intent": "read",
  "method": "portfolio.list",
  "args": {},
  "confidence": 0.97,
  "requires_confirmation": false,
  "missing_fields": [],
  "reason": null
}
```

`intent` dopuszcza `read | write | ask | clarify`; metoda pochodzi z powyższej
zamkniętej listy. Argumenty są walidowane osobno dla metody: odczyty mają `{}`,
`daily.run` opcjonalne `selection`, `ask.query`/`clarify.request` — `question`,
a zapisy — `instrument_query` i opcjonalny `symbol`; tylko `portfolio.add`
przyjmuje `quantity`, `avg_price`, `currency`. Nieznane pola na każdym poziomie,
błędne typy i niezgodność intencji z metodą są odrzucane przez restrykcyjny
Pydantic. Pewność musi być skończoną liczbą 0–1.

Centralna `CONFIRMATION_POLICY` jest źródłem prawdy: wszystkie dopuszczone
zapisy/usunięcia (w tym rejestracja `instrument.create` w istniejącym flow
wyszukiwania) mają `true`, odczyty, `ask` i doprecyzowanie — `false`.
Backend nadpisuje `requires_confirmation` modelu; model nie wybiera endpointów
ani nie wykonuje działań. Bezpośrednie `instrument.create` z modelu nie jest
obsługiwane: rejestracja nadal wymaga zweryfikowanego wyszukiwania i potwierdzenia
razem z dodaniem do listy. Aktualizacja istniejącej pozycji pozostaje poza MVP.

`confidence < 0.85`, jawna intencja `clarify` lub brak wymaganych danych
kończą się doprecyzowaniem bez wykonania i bez dodatkowej próby Gemini.
Braki mają ścieżki `args.quantity` itd.; waluta może być uzupełniona wyłącznie
z lokalnego katalogu. Zachowano `ActionPlan` dla regexów i maksymalnie czterech
powiązanych zapisów (pola braków `actions[0].quantity`); taki plan zawsze
wymaga potwierdzenia. MVP nie łączy odczytu/researchu i zapisu w jednym planie.

Przykłady obsługiwane bez modelu:

- `dodaj mi bending spoons do watcha`
- `dodaj PKO BP do watchlisty`
- `zdejmij PKO z watch i dodaj do portfela` → pytanie o ilość i średnią cenę,
  **bez usuwania z watchlisty**
- `zdejmij PKO z watch i dodaj do portfela 5 sztuk po 51,20 PLN`
- `kupiłem 5 akcji pko po 51,20`
- `sprzedałem dzis xeon.de po 150.801` → cała pozycja na jednoznacznym rachunku
- `sprzedałem dzis ilość 5.0827 xeon.de po 150.801 broker xtb account_type ike`
- `sprzedałem wczoraj PKO po 52`, `sprzedałem 2026-10-15 PKO po 52` lub
  `sprzedałem 15.10.2026 PKO po 52` → sprzedaż z podaną datą
- `dodaj 5 akcji PKO po 51,20 PLN do portfela`
- `dodaj PZU do portfolio 144 akcje po 51.70` → plan dla jednoznacznego wpisu PZU w katalogu
- `dodaj PZU do portfolio` → pytanie o ilość i średnią cenę, bez zapisu
- `usuń PKO z portfela` → pytanie o cenę sprzedaży całej pozycji

Reguły bezpieczeństwa:

- Dokładny symbol ma pierwszeństwo przed nazwą. Nazwy są dopasowywane do
  lokalnego katalogu, watchlisty i portfela, bez rozróżniania wielkości liter.
  Częściowa nazwa daje wyłącznie sugestie; kilka dopasowań lub brak wyniku
  wymaga ponownego polecenia z dokładnym symbolem. „Bending spoons” nie
  otrzyma wymyślonego tickera, jeśli nie ma jednoznacznego lokalnego wpisu.
- Dodawany instrument jest rozpoznawany z katalogu lub wyszukiwany przez
  Google Search. Po zatwierdzeniu kandydata bot najpierw rejestruje instrument
  przez `POST /instruments/manual`, potem dodaje pozycję. Ten endpoint nie
  wymaga obsługi tickera przez providerów cenowych; instrument może być
  niezaceniony do czasu dostępności notowań. Zwykłe `POST /instruments` nadal
  weryfikuje symbol przez providerów. `/watch` używa tej samej ścieżki co
  tekstowe dodawanie do watchlisty i portfela; `/unwatch` bez zmian.
- Waluta pochodzi z polecenia lub, przy jej braku, z katalogu. Brak ilości
  sprzedaży oznacza całe saldo pozycji; zakup wymaga podania ilości, a każda
  transakcja ceny. Rachunek jest dobierany tylko przy jednoznacznej pozycji;
  przy kilku rachunkach trzeba go wskazać. Braki są sprawdzane niezależnie od
  modelu. Odpowiedź na pytanie uzupełniające to **całe polecenie ponownie**,
  z brakującymi polami; MVP nie przechowuje niedokończonej rozmowy.
- Data sprzedaży jest wyświetlana przed zatwierdzeniem w strefie Europe/Warsaw.
  Dla wcześniejszego dnia, bez podanej godziny, zapis przyjmuje koniec tego dnia,
  a saldo pochodzi z historii ledgera. Kurs walutowy pochodzi z ostatniego
  dostępnego notowania nie późniejszego niż transakcja, wśród ostatnich 1000
  notowań; jeśli go brak, zapis jest blokowany. Ledger odrzuca sprzedaż, która
  powodowałaby przekroczenie salda w późniejszej historii.
- Dodanie, sprzedaż i zmiana ilości oznaczają zapis transakcji ewidencyjnej,
  nie złożenie zlecenia giełdowego.
  Po zatwierdzeniu i poprawnym zapisie pozycja jest widoczna w `/portfolio`
  oraz wybierana do `/daily`; sam wpis w katalogu lub tekst odpowiedzi AI
  nie tworzy pozycji portfela.
- Każdy gotowy plan zapisu wymaga przycisku **Zatwierdź**, również gdy parser uważa
  intencję za pewną. Wykorzystuje ten sam token, właściciela, prywatny czat,
  termin 5 minut i jednorazowe zużycie co `/watch`. Nowa wiadomość naturalnym
  językiem unieważnia poprzednią propozycję nawet wtedy, gdy wymaga doprecyzowania.
- Przed pierwszym zapisem ponownie walidowany jest **cały** plan. Dodania
  wykonywane są przed usunięciami; kolejność pokazuje podsumowanie. Obecne API
  nie zapewnia transakcji obejmującej kilka requestów: błąd zatrzymuje plan
  i wskazuje zakończone kroki oraz niepewny wynik ostatniej próby. Nie ma
  automatycznego retry ani rollbacku; sprawdź obie listy przed ponowieniem.

#### Lokalny model interpretera

Domyślnie `TELEGRAM_INTENT_LLM_ENABLED=true`: najpierw działają pełne,
konserwatywne wzorce zdań, a dla pozostałych poleceń interpreter używa
`TELEGRAM_INTENT_LLM_ENGINE=ollama`. Alternatywnie ustaw `lm_studio`.
`OLLAMA_MODEL` lub `LM_STUDIO_MODEL` musi wskazywać zainstalowany model;
ustaw `TELEGRAM_INTENT_LLM_ENABLED=false`, aby wyłączyć ten fallback.
Konfiguracja hosta, timeoutu i lokalnego fallbacku pozostaje zgodna z
[LLM_ARCHITECTURE.md](LLM_ARCHITECTURE.md). Silnik interpretera jest niezależny
od `LOCAL_LLM_ENGINE`, używanego do formatowania odpowiedzi `/ask`.

Zarządzany `deploy/93-local-model.conf` wybiera `qwen2.5:1.5b`. Dla interpretera
Ollamy fabryka jawnie włącza `format: "json"`, kontekst 2048, najwyżej 48
tokenów odpowiedzi, temperaturę 0 i `keep_alive=30m`; nie zmienia to zwykłego
formatowania odpowiedzi. Lokalny model wybiera wyłącznie nazwę jednej z sześciu
metod odczytowych bez argumentów. Python buduje i waliduje `IntentDecision`;
confidence tego ograniczonego klasyfikatora to próg `MIN_CONFIDENCE`, nie ocena
zwrócona przez model. Negacje i rozpoznane słowa mutacji omijają inferencję
lokalną. Nieznana/nieobsługiwana metoda przechodzi do pełnego interpretera Gemini.
Lokalny model nie tworzy planów zapisu. Zwykłe usuwanie obsługuje oba szyki:
`usuń BSP z watchlisty` oraz `usuń z watchlisty BSP`, bez wywołania modelu.

Interpreter intencji otrzymuje tylko bieżący tekst i kontrakt, **nie cały portfel**, i zwraca
wyłącznie JSON. Nie otrzymuje narzędzi, klienta backendu ani prawa do zapisu.
Interpreter intencji nie tworzy ani nie zgaduje tickerów. Rozpoznawanie
instrumentu jest osobnym krokiem; każdy zapis wymaga potwierdzenia.

`daily <nazwa instrumentu>` (także `zrób daily dla <nazwa>`) jest rozpoznawane
deterministycznie, przed LLM. Python łączy symbole portfela i watchlisty z nazwami
w katalogu. Dokładny ticker, jednoznaczny ticker bez sufiksu lub pełna nazwa
nie wymagają modelu. Pozostałe frazy, np. `Daily stooxx banks`, rozwiązuje
osobne wywołanie Ollamy: otrzymuje frazę oraz listę nazw i tickerów z portfela
i watchlisty (bez ilości i cen), a zwraca JSON `{"symbol":"X7PS.MI"}` lub
`{"symbol":null}`. Nie ma dopasowania po słowach ani podobieństwie znaków
w Pythonie. Timeout, błędny JSON, brak dopasowania lub ticker spoza listy
uruchamiają fallback do Gemini z tą samą listą, bez Google Search.
Jeden zwrócony ticker z listy wystarcza do uruchomienia daily, bez progu
confidence i dodatkowego potwierdzenia. Niepowodzenie obu modeli albo
niejednoznaczne dopasowanie dokładne wymaga podania tickera; briefing nie startuje.
Jawny pełny ticker z katalogu nadal jest dozwolony. Audyt rozróżnia wywołania
resolvera etapem `instrument_resolution` i zapisuje docelową komendę.
Pełny interpreter Gemini może też zwrócić `daily.run` z `args.instrument_query`
zamiast `args.selection`; nazwa przechodzi przez ten sam resolver.
Sam briefing nadal korzysta z istniejącej ścieżki `/daily SYMBOL` i jej LLM.

Lokalny interpreter ma osobny limit `TELEGRAM_INTENT_LOCAL_TIMEOUT=60` s,
uwzględniający zmierzony zimny start modelu na Pi (około 20 s).
Po błędzie wywołania, pustym wyniku lub niepoprawnym JSON/schemacie następuje
jedna próba `TELEGRAM_INTENT_GEMINI_MODEL=gemini-3.1-flash-lite`,
z limitem `TELEGRAM_INTENT_GEMINI_TIMEOUT=15` s. Search i router Search
są jawnie wyłączone dla tej próby, niezależnie od ustawień researchu.
Rejestr zapisuje ją jako `intent_parse`, z tokenami i bez zużycia Search.
Niska pewność poprawnego planu, brak danych finansowych i niejednoznaczny
instrument wymagają doprecyzowania, nie kolejnego modelu. Wyłączenie
`TELEGRAM_INTENT_LLM_ENABLED` wyłącza też fallback. Gemini nie wykonuje planów.
Ilość i cena zakupu przyjmują najwyżej cztery miejsca po przecinku, również
w zapisie z przecinkiem, np. `0,1234 sztuki po 51,2345 PLN`.

Jeśli nazwy nie ma w katalogu, bot uruchamia Gemini Google Search i pokazuje
znaleziony symbol oraz plan. Linki grounding są dołączane, jeśli provider je
zwróci; ich brak nie blokuje propozycji, ale bot wyświetli ostrzeżenie.
Dopiero przycisk „Zatwierdź” rejestruje instrument przez API, a następnie
wykonuje dodanie do watchlisty lub portfolio. API nadal weryfikuje symbol u
dostawcy cen. Dla GPW/WSE lokalna normalizacja dodaje providerowy sufiks
`.WA` do symbolu bez sufiksu (np. `PZU` → `PZU.WA`) przed tą weryfikacją.

Plan ma `confidence`, `actions[]`, `missing_fields` i obowiązkowe
`needs_confirmation=true`. Akcja zawiera `type`, `instrument_query`, opcjonalny
`symbol`, `quantity`, `avg_price`, `currency` i `fx_rate_to_base`. Odpowiedź
modelu jest normalizowana przed walidacją: aliasy ticker/wolumen/cena/kurs,
małe litery w walucie i rachunku oraz liczby z przecinkiem są akceptowane.
Daty `DD.MM.YYYY` są konwertowane do ISO; niepełny rok wymaga doprecyzowania.
Jawny kurs walutowy jest pokazany w podsumowaniu i zapisywany zamiast kursu
pobranego z rynku. Dozwolone typy:
`watchlist_add`, `watchlist_remove`, `portfolio_add`, `portfolio_remove`.
Schemat nadal odrzuca nieznane pola/typy i nieprawidłowe zakresy liczb.
Każda zmiana portfela wymaga zatwierdzenia podsumowania przyciskiem; sam model
nie wykonuje zapisu.
Próg pewności to **0.85**, a limit wejścia 1000 znaków. Po wyczerpaniu
fallbacku błędny JSON lub awaria nie tworzą propozycji. Za niska pewność
wymaga doprecyzowania. Żadna z tych sytuacji nie zapisuje danych.

Zdalny fallback otrzymuje wyłącznie polecenie i kontrakt, bez całego portfela
lub katalogu. Weryfikacja nieznanego instrumentu przez Search pozostaje osobnym
krokiem. Włączony LLM nie
omija lokalnego resolvera ani potwierdzeń.

### Status cen

Dla każdej pokazanej pozycji bot odczytuje `GET /instruments/{symbol}/prices?limit=1`. Odczyt nie uruchamia refreshu.

`/portfolio` renderuje zwartą tabelę HTML (`Nazwa`, `Wal`, `Ilość`, `Średnia`, `Cena`, ✅/❌) z nazwami jak w `/fx`/`/exposure`. Waluta jest raz w kolumnie `Wal`. Jeden czas w nagłówku to najnowszy `fetched_at` spośród pozycji (Europe/Warsaw); przy wierszu ✅ oznacza cenę z dziś CET/CEST (`timestamp`), ❌ starsze lub brak. `/watchlist` nadal pokazuje pełny status cen w osobnej linii: waluta, źródło, **czas notowania** (`timestamp`) i **czas pobrania** (`fetched_at`) w CET/CEST.

- Notowanie z bieżącej daty Europe/Warsaw: w `/portfolio` ✅; w `/watchlist` „dane dzienne z dziś (nie live)”.
- Starsza data: w `/portfolio` ❌; w `/watchlist` „nieaktualna (starsza niż dziś)”, nawet jeśli cenę pobrano dziś.
- Brak ceny/historii lub błąd odczytu: w `/portfolio` ❌ i `—`; w `/watchlist` „brak danych” / „status niedostępny”. Lista nadal pokazuje pozycje.
- Brak prawidłowego czasu lub czas z przyszłej daty: w `/portfolio` ❌; w `/watchlist` aktualność nieznana.

To konserwatywna reguła dzienna, **bez kalendarza sesji giełdowych**: w weekend lub święto ostatnie notowanie też będzie opisane jako starsze niż dziś. Timestamp pobrania nie dowodzi, że provider opublikował nowe notowanie. Brak źródła lub czasu jest jawnie oznaczony. Długie listy są skracane z liczbą pominiętych pozycji.

### Testowanie

```sh
python -m pytest -q tests/test_telegram_actions.py tests/test_telegram_bot.py tests/test_deploy_workflow.py tests/test_compose.py
python -m pytest -q
```

Po deployu sprawdź w prywatnym czacie:

1. `/start`, `/health`, `/portfolio`, `/watchlist` — w tym pozycję bez ceny.
2. `/watch SYMBOL` dla symbolu nieobecnego na watchliście: przed zatwierdzeniem `/watchlist` nie może pokazać nowego wpisu. Zatwierdź i sprawdź listę.
3. Ponownie kliknij **Zatwierdź**: brak drugiego zapisu. Wyślij ponownie `/watch SYMBOL`: jawny duplikat.
4. `/unwatch SYMBOL` → **Anuluj**: wpis pozostaje; powtórz i zatwierdź: wpis znika. Ponowna komenda pokazuje brak wpisu.
5. Sprawdź propozycję po 5 minutach, po nowej propozycji i po restarcie: stary callback nic nie zmienia.
6. Sprawdź odmowę dla innego użytkownika i czatu grupowego oraz jawny błąd przy niedostępnym backendzie.

Backup/restore PostgreSQL nie jest częścią tego rozszerzenia.

## Kierunek rozwoju (poza obecnym MVP)

Poniższe dodatkowe komendy portfela/ustawień, rozszerzony dialog, aktualizacja
pozycji i edycja propozycji to plan. Obecny, węższy zakres języka naturalnego
opisano powyżej.

### Zasada działania

Użytkownik może wpisać komendę lub zwykłe zdanie. Pytania informacyjne mogą otrzymać odpowiedź bez modyfikowania danych. Każda operacja zmieniająca portfel, watchlistę lub ustawienia wymaga osobnego potwierdzenia przyciskami inline.

```text
Użytkownik → Telegram → kontrola telegram_user_id
                      → rozpoznanie komendy / języka naturalnego
                      → odpowiedź informacyjna LUB propozycja działania
                      → deterministyczna walidacja i ostrzeżenia
                      → [Zatwierdź] [Anuluj] [Edytuj]
                      → ponowna walidacja i zapis
                      → potwierdzenie wyniku
```

## Komendy jawne (proponowane)

| Komenda | Działanie |
|---|---|
| `/start` | Informacja powitalna i dostępne komendy |
| `/help` | Pomoc |
| `/portfolio` | Podsumowanie portfela |
| `/watchlist` | Lista obserwowanych |
| `/watch SYMBOL` | Propozycja dodania do obserwacji |
| `/unwatch SYMBOL` | Propozycja usunięcia z obserwacji |
| `/add SYMBOL ILOŚĆ @ CENA WALUTA` | Propozycja dodania pozycji |
| `/edit ...` | Propozycja edycji pozycji; dokładny format do ustalenia |
| `/remove SYMBOL` | Propozycja usunięcia pozycji |
| `/settings` | Odczyt ustawień |
| `/config alert PROCENT` | Propozycja zmiany progu alertu |
| `/config currency KOD` | Propozycja zmiany waluty bazowej |
| `/cancel` | Anulowanie bieżącej propozycji, jeśli istnieje |

Nazwy komend i argumenty należy ustalić przed implementacją. Wartości niejednoznaczne bot ma doprecyzować, a nie zgadywać.

## Naturalny język

Przykład:

```text
Użytkownik: Dodaj do portfela 10 akcji VWCE po 108 euro
Bot: Proponuję dodać 10 VWCE po 108 EUR.
     Ostatnia znana cena: 110.50 EUR (10:00 UTC). Potwierdzić?
     [✅ Zatwierdź] [✏️ Edytuj] [❌ Anuluj]
```

Możliwe intencje:

- portfel: dodaj / edytuj / usuń pozycję;
- obserwacja: obserwuj / przestań obserwować;
- ustawienia: próg alertu / waluta bazowa;
- odczyt: pokaż portfel, watchlistę, ustawienia;
- pytanie analityczne: obliczenia Analytics, odpowiedź z oznaczeniem aktualności.

LLM zwraca typowaną propozycję lub pytanie o brakujące informacje. Kod aplikacji sprawdza instrument, format liczb, walutę, zakresy oraz bieżący stan. Model nie wykonuje zapisu.

## Zatwierdzenie i ryzyka

- Każde potwierdzenie jest wyraźne — również dla małych zmian.
- Dodatkowe ostrzeżenie wymagane przy dużej wartości, znacznej różnicy od ostatniej znanej ceny, usuwaniu/operacji krytycznej albo brakujących/starych danych.
- Ostrzeżenia informują, ale nie znoszą walidacji domenowej. Niebezpieczna lub niepoprawna operacja nie może zostać zatwierdzona.
- Przyciski są powiązane z `pending_action_id`, właścicielem i terminem ważności. Odrzuć callback innego użytkownika, powtórne kliknięcie i wygasłą propozycję.
- „Edytuj” rozpoczyna nową walidację i pokazuje zaktualizowane podsumowanie do ponownego potwierdzenia.
- Sprzedaż/zmiana pozycji wymaga precyzyjnego modelu transakcji; nie interpretuj skrótowych wiadomości niejednoznacznych jako zlecenia.

## Zasady UX i Telegrama

- Utrzymuj wiadomości krótkie; porcjuj większe raporty zgodnie z limitem Telegrama i bez dzielenia środka tabeli.
- Używaj stałego formatowania, numerów tysięcy i jawnego kodu waluty; unikaj niejednoznacznych separatorów dziesiętnych.
- Edytuj oryginalną wiadomość z propozycją, jeśli to możliwe; po zakończeniu usuń lub wyłącz przyciski.
- Przy braku danych odpowiadaj, że wycena jest niedostępna/nieaktualna, podając jej znacznik czasu.
- Polling jest prostym wyborem dla prywatnego Raspberry Pi i nie wymaga publicznego portu; webhook wymaga publicznego HTTPS.
- Ogranicz bot do dozwolonych identyfikatorów Telegrama. Nie przyjmuj autoryzacji wyłącznie po nazwie użytkownika.

## Przypadki brzegowe

```text
Nieznany symbol       → zapytaj o rynek/identyfikator, nic nie zapisuj
Brak ilości lub ceny  → dopytaj o brakujące pole
LLM niedostępny       → komendy jawne i komunikat o ograniczeniu
Cena nieaktualna      → pokaż timestamp; nie twierdź, że jest bieżąca
Powtórzony callback   → pokaż poprzedni wynik, nie wykonuj drugi raz
Nieautoryzowany user  → odmowa bez ujawniania informacji portfelowych
```
