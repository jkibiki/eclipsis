# Kontrakt dziennego briefingu

> **Status:** proponowany kontrakt MVP, wersja 1. Pelny generator narracji pozostaje szkieletem. Od 2026-10-17 istnieje osobny, ograniczony runner recznego testu; nie jest automatycznym daily briefingiem.

Osobny fundament przechowywania notatek per instrument i składania dziennych/
tygodniowych digestów jest już dostępny w `briefing/pipeline.py`, z kontraktami
`briefing/storage_schemas.py`. Nie implementuje jeszcze opisanej niżej ścieżki
LLM/Telegram; granice i ograniczenia opisano w
[architekturze](ARCHITECTURE.md#fundament-trwałych-briefingów-zaimplementowany).

## Reczny test na Pi (2026-10-17)

`briefing/manual_research.py`, `briefing/manual_run.py` i
`scripts/run_manual_briefing.py` lacza istniejacy pipeline z metered Gemini API.
Zakres wybiera operator: portfolio i watchlista, samo portfolio, sama watchlista
lub jeden symbol z tych list. Nie ma limitu jednej pozycji na liste; symbole sa
deduplikowane. Tylko `gemini-3.1-flash-lite`, jedno wywolanie na
instrument, bez retry/fallbacku i schedulera. Nie wysylamy ilosci, cen zakupu,
wartosci ani wag. Do poprzedniego kontekstu trafia ograniczone DTO, nie caly raport.

## Aktualne raporty ręczne

`/daily` analizuje wczoraj od lokalnej północy oraz dziś do `as_of` w Europe/Warsaw;
prompt rozdziela ustalenia z obu dni i przy zamkniętym rynku wskazuje datę
najnowszej dostępnej sesji. `/weekly` obejmuje bieżący tydzień ISO od poniedziałku
do `as_of` i osobno sprawdza następny tydzień pod kątem publikacji wyników,
earnings calls, makro, dywidend i wydarzeń indeksowych. Daty/godziny i status
potwierdzenia muszą wynikać ze źródeł; brak potwierdzenia nie oznacza braku
wydarzeń.

Obie komendy są ręczne, autoryzowane i wysyłają osobną notatkę na instrument.
Nie ma schedulera, retry ani dodatkowego wywołania tłumaczącego. ETF z ISIN
z prefiksem `PL` dostaje prompt po polsku; pozostałe ETF-y prompt po angielsku
i końcową syntezę po polsku. Instrumenty inne niż ETF nadal używają promptu
polskiego. Bieżące szablony są w `config/prompts.toml`; `prompts_old.toml`
zachowuje poprzednią treść daily i zawiera też warianty English/weekly.

Na zadanie operatora dostepne sa w prywatnym Telegramie:

- `/daily` — wszystkie instrumenty portfolio i watchlisty;
- `/daily portfolio` — tylko portfolio;
- `/daily watchlist` — tylko watchlista;
- `/daily SYMBOL` — jeden instrument z portfolio lub watchlisty, np. `/daily VWCE.DE`.

Nazwy zakresow i symbole nie rozrozniaja wielkosci liter; symbole sa dopasowywane
dokladnie do portfolio/watchlisty, bez zgadywania przy wyborze. Przy powiazaniu
z katalogiem runner stosuje jawne aliasy `100D.UK` -> `100D.L`,
`ETFBDIVPL.PL` -> `ETFBDIVPL.WA`, `ETFBW20TR.PL` -> `ETFBW20TR.WA`,
`PKOBP` -> `PKO.WA`, `PZU` -> `PZU.WA` i `X7PS.DE` -> `X7PS.MI`.
Research korzysta z metadanych kanonicznego wpisu; historia ledgera nie jest
przepisywana. Nieznany symbol lub brak katalogu daje instrukcje rejestracji
przed wywolaniem AI. Jeden symbol w obu listach oznacza jedno wywolanie.
Pusta wybrana lista daje jawny blad; pelny
`/daily` moze korzystac z jednej niepustej listy, jesli druga jest pusta.
Symbol tylko w katalogu wymaga najpierw dodania do portfolio lub watchlisty:
obecny kontrakt zapisu wymaga rzeczywistego powodu wlaczenia do briefingu.

Nie ma harmonogramu. Po autoryzacji bot potwierdza start, uruchamia
ten sam runner i wysyla notatki per instrument. Komenda wymusza tylko Lite
i timeout 90 s, bez retry, fallbacku ani lokalnego LLM. Bledy sa zglaszane
w Telegramie, a nie automatycznie ponawiane. Kazde wywolanie tworzy nowy
research i moze naliczyc tokeny; nie jest ponowna wysylka starego digestu.
Brakujace metadane katalogu uzupelnia sie jawnie przez CLI, nie automatycznie
z `/daily`. Bot musi miec dostep do DB, wlaczony Search i strict router false.

Na koniec telegramowego `/daily` bot odczytuje i wysyla raport `/quota`,
po wszystkich wiadomosciach instrumentow lub po zgloszonym bledzie briefingu.
Korzysta ze wspolnej sciezki raportowania z reczna komenda, bez HTML,
z zachowaniem calej tresci przez podzial dlugich raportow. Lokalny budzet
odczytywany jest po zuzyciu; dane Monitoring nadal moga byc opoznione lub
niedostepne i pozostaja jawnie oznaczone. Nie jest to kolejne zapytanie LLM.
Raport jest probowany takze po bledzie transportu Telegrama lub blednych
argumentach; nie ponawiamy wysylki briefingu. Awaria transportu moze oczywiscie
uniemozliwic dostarczenie samego raportu. Odmowa autoryzacji nie ujawnia quota.
CLI zachowuje swoj dotychczasowy wynik; ta zmiana dotyczy komendy bota.

Podglad nie wywoluje AI i niczego nie zapisuje:

```bash
.venv/bin/python -m scripts.run_manual_briefing
```

Generowanie wymaga jawnego `--execute`, Search opt-in true i strict router false.
`--send-telegram` dodatkowo wlacza pojedyncza probe dostarczenia do prywatnego
`TELEGRAM_ALLOWED_USER_ID`; nie do dowolnego chat_id. Brakujace wpisy katalogu
trzeba zarejestrowac jawnie przez `--register-instrument SYMBOL:STOCK:PLN`
(lub ETF i odpowiednia walute). Istniejacych metadanych, portfela i watchlisty
runner nie nadpisuje. Nie dodaje instrumentow spoza wybranego zakresu.

### Edycja promptu

Cala stala tresc wejscia Gemini jest w jednym pliku
[config/prompts.toml](../config/prompts.toml), w sekcji `[prompts]`:

- `daily_research`: instrukcja researchu pojedynczego instrumentu dla `/daily` i CLI.
- `gemini_request`: instrukcja wspolna, dodawana przed pytaniem zarowno dla `/daily`, jak i `/ask`.

Edytuj tekst miedzy potrojnymi cudzyslowami. Zachowaj `$context_json` w
`daily_research` oraz `$current_date` i `$question` w `gemini_request`.
Program podstawia tam date, pytanie i dane instrumentu; tych danych nie wpisuje
sie recznie do konfiguracji. Zwykly znak dolara w szablonie zapisuj jako `$$`.
Nie dodawaj tam hasel ani kluczy API. `gemini_request` pozostaje bez zmian;
edytowanie polecen moze zmienic zachowanie Search i jakosc odpowiedzi.

Nowa tresc pliku dziala od kolejnego zapytania, bez restartu bota. Brak pliku,
blad TOML, pusty szablon lub usuniety/nieznany znacznik daje blad konfiguracji
przed HTTP i rezerwacja budzetu. Nie wracamy po cichu do zaszytego promptu.
Domyslna sciezka dziala niezaleznie od katalogu uruchomienia.

Opcjonalne `ECLIPSIS_PROMPTS_FILE` wskazuje inny plik TOML o tym samym ukladzie.
Sciezki wzgledne liczone sa od katalogu projektu, obslugiwane jest tez `~`.
Prywatna kopia poza repo pozwala oddzielic wlasne instrukcje od aktualizacji
kodu. Zmiana samej sciezki w konfiguracji uslugi wymaga restartu; zmiana tresci
juz wskazanego pliku nie wymaga restartu. Plik jest UTF-8 (obslugiwany BOM).
Poprzednia wersja jest w [config/prompts_old.toml](../config/prompts_old.toml).
Aby ja przywrocic, ustaw `ECLIPSIS_PROMPTS_FILE=config/prompts_old.toml`
w srodowisku bota i zrestartuj usluge. Usun ustawienie, aby wrocic do nowej wersji.
Ostrzezenia Search i formatowanie wyjscia to logika aplikacji, nie instrukcje
wysylane do modelu; nie znajduja sie w tym pliku.

### Przetwarzanie odpowiedzi

Aktualny adapter `manual-instrument-v2-text` domyslnie prosi Gemini o zwykly tekst
do 300 slow, bez schematu i bez zadania JSON. To instrukcja, nie twardy limit.
Program zachowuje odpowiedz, a `BriefingPayload` tworzy sam, bez drugiego LLM,
Ollamy lub Bielika. Nie rozpoznaje automatycznie zdarzen, istotnosci ani tez.
Pojedynczy element `research_text` jest koperta notatki, nie zweryfikowanym
faktem. Pelny tekst i linki pozostaja w `rendered_markdown`; ograniczony
`fact_summary` jest tylko fragmentem, z oznaczeniem skrocenia przy dlugim tekscie.

Dodatnie `queries` i `chunks` w metadanych API potwierdzaja uzycie Search,
nie prawdziwosc faktow. Bez potwierdzenia wynik NIE blokuje briefingu:
notatka ma `research_unconfirmed` i wyrazne ostrzezenie w wiadomosci.
Ostrzezenie zostaje tez w skrocie i summary_bullets, zamiast przekazywac
niepotwierdzona tresc jako historyczne ustalenie do kolejnego promptu.
Brak metadanych nie oznacza zmierzonego zera ani dowodu niewykonania Search.
Zachowujemy rezerwacje budzetu i nie ponawiamy zapytania.

Notatki z niepustym tekstem sa zapisywane z `partial`, kazda osobnym commitem DB.
Digest sklada tylko notatki danego przebiegu: zakres wyboru
`[as_of, as_of + 1 mikrosekunda)`, nie caly historyczny dzien. Okna researchu
wczoraj/dzis sa liczone oddzielnie w Europe/Warsaw, rowniez przy zmianie czasu.
Digest `manual-digest-v2-per-instrument` pozostaje zapisem calego przebiegu,
ale NIE jest wysylany jako jedna wspolna wiadomosc. Kazdy unikalny instrument
dostaje osobna wiadomosc w kolejnosci portfolio, potem watchlista. Jeden symbol
w obu zakresach oznacza jedno zapytanie i jedna notatke. Przy przekroczeniu
limitu dluga notatka jest dzielona tylko w ramach tego instrumentu; kolejne
czesci powtarzaja tytul instrumentu i ewentualne ostrzezenie Search. Tresc jest escapowana
przez istniejacy renderer HTML. Nie laczymy fragmentow roznych instrumentow.
Przed renderem HTML notatka przechodzi przez lokalny, deterministyczny
formatter `briefing/formatting.py` (`format_briefing`, bez drugiego wywolania
LLM): rozpoznane sekcje (`Podsumowanie:`, `## Ryzyka`, `NASTEPNE KROKI` itd.)
dostaja naglowki `## 📌 Podsumowanie`, `## ✅ Co zrobiono`,
`## ⚠️ Ryzyka / Uwagi`, `## 🛠️ Następne kroki`, `## 📎 Metryki / Kontekst`;
punkty `-`/`*`/`•` zamieniaja sie na emoji sekcji (poza sekcja `🔹`), etykiety
`Termin:`, `Właściciel:`, `Status:`, `Wpływ:`, `Priorytet:` sa pogrubiane, a
wybrane slowa kluczowe pogrubiane oszczednie (max 2 na linie). Bloki kodu i
tabele zostaja bez zmian. Gdy wynik jest pusty, traci tresc lub psuje bloki
kodu, wysylany jest surowy tekst. W bazie zostaje surowa notatka; mapowania i
listy sa stalymi na poczatku modulu.
Tytul i pierwszy naglowek notatki maja format `Briefing <nazwa> <ticker>`,
np. `Briefing Apple Inc. AAPL`, z metadanych `Instrument.name` i `Instrument.symbol`.
Pusta nazwa lub nazwa rowna tickerowi daje `Briefing <ticker>`. Nazwa jest
literalnymi, escapowanymi danymi, rowniez w kontynuacjach i pozycjach digestu.
Log rozpoczecia researchu zawiera nazwe, ticker i ID, bez promptu ani odpowiedzi.
Brakujaca nazwe istniejacego wpisu katalogowego mozna uzupelnic przez
`PATCH /instruments/AAPL` z JSON `{"name":"Apple Inc."}`. Nie zmienia to tickera,
portfela ani historycznych raportow; nowe notatki korzystaja z aktualnej nazwy.
Symbol tylko w portfolio/watchliscie wymaga najpierw `POST /instruments`
z jawna nazwa i typem aktywa. Nazwy nie sa automatycznie pobierane z sieci.
Pelny strukturyzowany kontrakt `BriefOutput` ponizej nadal nie jest wdrozony.

Raport jest zapisany przed dostarczeniem. Kazda notatka i nadrzedny digest maja
wlasny `delivery_status`: `sending`, `sent` lub przy niepewnym bledzie `unknown`.
Blad dostarczenia drugiej notatki nie kasuje `sent` pierwszej. Automatycznego
resendu nie ma; blad Telegrama nadal zatrzymuje pozostala wysylke, a blad API,
budzetu lub bazy moze zatrzymac generowanie. Nowa polityka ostrzegania dotyczy
braku potwierdzenia Search, nie obchodzenia innych bledow i limitow.
Stary digest v1 nie jest dostarczany nowa sciezka. Ponowne uzycie zajetego
`as_of` jest odrzucane. Nowe `--execute`
z nowym `as_of` to nowy, potencjalnie platny przebieg, nie wznowienie.

Prywatne odpowiedzi, wynik i status dostarczenia sa w
`~/.local/state/eclipsis/manual-briefing/<UTC-run>/`, katalog 0700, pliki 0600.
Surowa odpowiedz jest zapisywana przed walidacja. Nie trafia do commita ani
logow komponentowych. Nieudana walidacja pozostawia checkpoint do analizy
bez regeneracji. Rejestr tokenow i Search dziala niezaleznie od tych plikow.

Historyczny pierwszy live przebieg (adapter JSON v1) wykonal dokladnie 2 HTTP 200: input 1304/1308,
output 602/919, thinking brak pola. Nie zwrocono metadanych Search;
model dodatkowo opisal sobote jako dzien sesji ETF. Pierwotny raport testowy
zostal wyslany jako 1 czesc, potem wyslano sprostowanie. Dwie notatki i digest
oznaczono `failed`, zachowujac oryginalna tresc i historyczny `sent` dla audytu;
repozytorium wyklucza je z kolejnych syntez. Nowa bramka odrzucila obie
zachowane odpowiedzi offline. Nie wykonywano dodatkowych wywolan Gemini.
Zachowane rezerwacje Search: 32 + 32, stan budzetu 59 -> 123/4000.
Historyczny wynik v1: mechanika dziala, jakosc/research NIEZALICZONE.

Live po wdrozeniu v2, 17 pazdziernika 16:27:19-16:27:28 UTC: dokladnie dwa
wywolania Lite HTTP 200. Input 529/533, output 599/982, thinking brak pola;
Search po 2 queries na instrument. Dwie osobne wiadomosci przyjete przez
Telegram, `sent` dla obu notatek i digestu. Ochronny budzet 223 -> 229/4000.
Fingerprinty portfolio/watchlisty bez zmian, bot po tescie active. Pelna
niezalezna weryfikacja rynkowych twierdzen nie byla czescia testu; `partial`
pozostaje. Scenariusz bez Search jest potwierdzony testami z mockami, bez
dodatkowych platnych zapytan. Nie uruchamiac jeszcze schedulera.

## Cel i wejścia

Jeden poranny briefing Telegram ma wyjaśniać, co było ważne **wczoraj**, co jest zaplanowane **dziś** i jakie może mieć znaczenie dla ETF-ów/portfela użytkownika. Nie jest raportem księgowym ani instrukcją zawierania transakcji.

Wejście `BriefInput`:

- `report_date`: „dziś” w strefie IANA z `user_preferences.timezone`, nie data serwera;
- `context`: `AnalystContext` w trybie `daily_brief`, zgodny z [LLM_CONTEXT.md](LLM_CONTEXT.md);
- `data_as_of`: świadomy strefy czas punktu odcięcia danych;
- kontekst zawiera snapshoty portfela i watchlisty, ranking wydarzeń, wybrane wcześniejsze raporty, pamięć, tezy oraz preferencje;
- brak snapshotu, niepełny skład ETF, awarie źródeł i stare dane są jawne w `warnings`, a nie zamieniane na puste „poprawne” dane.

Okna kalendarzowe: wczoraj `[00:00 wczoraj, 00:00 dziś)`, dziś `[00:00 dziś, 00:00 jutro)` w strefie użytkownika, następnie konwersja do UTC (również przy zmianie czasu). Fakty z dziś do punktu odcięcia oznaczamy jako już opublikowane; przyszłe wydarzenia jako zaplanowane, nigdy jako wyniki. Newsy dobieramy po czasie publikacji, earnings/makro po czasie zdarzenia. Nieznana godzina pozostaje „godzina niepotwierdzona”.

## Etapy przetwarzania i granice odpowiedzialności

1. Scheduler sprawdza autoryzowanego odbiorcę, preferencje i klucz `(user_id, daily_brief, report_date)`.
2. Data Collector i Market Events normalizują źródła, deduplikują wydarzenia i oceniają aktualność.
3. Analytics liczy ekspozycje oraz ranking. Powód powiązania: pozycja bezpośrednia, składnik ETF, sektor/kraj lub watchlista. Wagi pośrednie liczy Decimal; niepełny skład nie udaje pełnego pokrycia.
4. Context Builder ogranicza dane i pamięć; Report Generator buduje wejście sekcji z maksymalnie 8 wydarzeń domyślnie.
5. LLM Analyst syntetyzuje znaczenie, scenariusze i porównania tez wyłącznie na podstawie wejścia.
6. Report Generator waliduje schemat, odwołania do znanych `event_id`/`thesis_id`, rozdzielenie faktów od interpretacji, ograniczenia długości i obecność ostrzeżeń. Niepoprawny wynik → fallback.
7. Aplikacja zapisuje raport, wersję kontraktu, identyfikatory snapshotów/źródeł oraz status. Adapter Telegram renderuje i wysyła; zapisuje status dostarczenia oddzielnie.

**Deterministyczne:** zakres dat, odczyt/autoryzacja, wyliczenia, ranking, selekcja kontekstu, daty/źródła, walidacja, formatowanie, limity i fallback.

**LLM:** zwięzła synteza, ostrożne wyjaśnienie możliwego wpływu oraz ocena, czy dane wspierają/osłabiają tezę. LLM nie wyznacza wag, nie uzupełnia faktów „z pamięci modelu”, nie zapisuje portfela i nie wysyła wiadomości.

## Sekcje i wynik

`AnalystResponse.sections` zawiera sekcje o kluczach:

| Klucz | Sekcja | Treść |
|---|---|---|
| `yesterday` | Najważniejsze od wczoraj | 2–3 fakty i źródłowe `event_ids`; bez ogólnego feedu newsów |
| `today` | Co dziś może ruszyć rynkiem | Najważniejsze wyniki/makro, godzina ze strefą albo jawny brak godziny |
| `portfolio_impact` | Co to znaczy dla mnie | Powiązanie z ETF/portfelem, fakty osobno od interpretacji i niepewności |
| `thesis_review` | Względem wcześniejszych tez | `thesis_comparisons` ze wskazaniem tezy i nowych zdarzeń; przy braku pamięci „brak zapisanej tezy do porównania” |
| `limitations` | Dane i ograniczenia | Punkt odcięcia, stare/brakujące źródła, zakres składu ETF |

`BriefOutput` zawiera `report_date`, `data_as_of`, `generated_at`, `status` (`ready`, `partial`, `fallback`), ustrukturyzowaną `analysis`, `telegram_messages` oraz `warnings`. `ready` nie oznacza udanej wysyłki. Wynik nie zawiera poleceń zmian portfela.

## Telegram: długość i styl

- Domyślnie polski, krótkie nagłówki i punkty, 2–3 wnioski zamiast eseju. Styl rzeczowy, bez kategorycznych prognoz ani zaleceń kupna/sprzedaży.
- Osobna wiadomosc na kazdy unikalny instrument; nie laczymy roznych instrumentow w jednym tekscie. To jeden cykl briefingu z wieloma wiadomosciami, nie wiele zapytan dla tego samego symbolu.
- W v2 renderer dzieli bardzo dluga notatke na fragmenty do 3500 jednostek UTF-16. Kontynuacja zawiera symbol i ostrzezenie Search, jesli dotyczy; calosc pozostaje ponizej 3900. Nie usuwamy ostrzezen ani nie laczymy fragmentow roznych instrumentow.
- Gemini zwraca zwykly tekst; wysylka uzywa bezpiecznego HTML (`parse_mode=HTML`) z escapowaniem niezaufanej tresci. Nie wykonuje instrukcji ani dowolnego HTML napisanego przez model.
- Linki i daty zachowujemy z odpowiedzi. V2 nie weryfikuje niezaleznie wszystkich adresow i faktow, nie dopisuje tez nowych zrodel. Docelowy kontrakt strukturyzowany powinien powiazac cytowania z metadanymi dostawcy.

## Braki danych, awarie i niepewność

| Sytuacja | Zachowanie |
|---|---|
| Brak portfela/składu ETF | Raport z watchlisty lub ogólny, jawnie bez personalizacji/bez pełnego pokrycia |
| Awaria jednego źródła | `partial`; ostatnie poprawne dane tylko z datą i oznaczeniem nieaktualności |
| Brak wydarzeń | „Nie znaleziono wydarzeń w dostępnych źródłach”, nie „nic się nie wydarzyło” |
| Brak potwierdzenia Search | V2: `partial`, wyrazne ostrzezenie przy instrumencie, bez blokady pozostalych wiadomosci i bez automatycznej regeneracji |
| Timeout/błędna struktura LLM | `fallback`: szablon wczoraj/dziś z faktami, źródłami i brakami; bez interpretacji wpływu |
| Brak danych rynkowych | `fallback`: krótki komunikat o niedostępności danych, bez zmyślonych wydarzeń |
| Brak/wygaśnięcie pamięci | Bez porównania historycznego; nie odtwarzaj wcześniejszych tez z modelu |
| Błąd Telegrama | V2: `unknown` dla niepewnej wysylki i przerwanie pozostalych; wczesniejsze `sent` pozostaja. Bez automatycznego resend. Docelowe ograniczone retry moze dotyczyc tylko zapisanej tresci, nigdy ponownej generacji |

Każdy fakt ma źródło i czas; `data_as_of` nie gwarantuje, że wszystkie dane są równie świeże. Progi aktualności zależą od typu źródła (np. dzienny skład ETF vs kalendarz wyników), są konfigurowane poza LLM. Interpretacje używają „może”, wskazują założenia i luki. Sprzeczne źródła pozostają oznaczone jako sprzeczne; ocena modelu nie rozstrzyga faktów.

## Kryteria przyszłego wdrożenia

Testy implementacji powinny objąć zmianę czasu, opublikowane vs zaplanowane wyniki, niepełny skład ETF, obce/wygasłe tezy, awarię LLM, brak źródeł, UTF-16 oraz retry bez ponownej generacji. Obecne testy szkieletu sprawdzają tylko DTO i jawny brak implementacji.
