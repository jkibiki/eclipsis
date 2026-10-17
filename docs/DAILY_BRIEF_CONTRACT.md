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
Zakres jest celowo maly: dokladnie jedna pozycja portfolio i jedna watchlisty,
deduplikowane po symbolu, tylko `gemini-3.1-flash-lite`, jedno wywolanie na
instrument, bez retry/fallbacku i schedulera. Nie wysylamy ilosci, cen zakupu,
wartosci ani wag. Do poprzedniego kontekstu trafia ograniczone DTO, nie caly raport.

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

Research zwraca `BriefingPayload` jako JSON, do 3 elementow na instrument.
Walidujemy schemat, identyfikator, brak fikcyjnego lineage i HTTP(S) URL zrodel.
Po tescie live dodano wymog dodatnich `queries` i `chunks` z metadanych API:
samo wlaczenie narzedzia, JSON i linki napisane przez model nie potwierdzaja
Search. Bez grounding wynik zostaje odrzucony przed zapisem notatki i wysylka,
bez kolejnego wywolania AI. Nawet potwierdzone grounding nie weryfikuje faktow.

Udane strukturalnie notatki sa zapisywane z `partial`, kazda osobnym commitem DB.
Digest sklada tylko notatki danego przebiegu: zakres wyboru
`[as_of, as_of + 1 mikrosekunda)`, nie caly historyczny dzien. Okna researchu
wczoraj/dzis sa liczone oddzielnie w Europe/Warsaw, rowniez przy zmianie czasu.
Renderowanie zachowuje pelne notatki i zrodla oraz oznaczenie TESTOWY; uzywa
istniejacego bezpiecznego HTML Telegrama. Nie wdraza jeszcze docelowego limitu
1-2 wiadomosci po 3500 UTF-16 ani pelnego kontraktu `BriefOutput` ponizej.

Raport jest zapisany przed dostarczeniem. `delivery_status` przechodzi przez
`sending` do `sent`, a przy niepewnym bledzie do `unknown`; automatycznego
resendu nie ma. Ponowne uzycie zajetego `as_of` jest odrzucane. Nowe `--execute`
z nowym `as_of` to nowy, potencjalnie platny przebieg, nie wznowienie.

Prywatne odpowiedzi, wynik i status dostarczenia sa w
`~/.local/state/eclipsis/manual-briefing/<UTC-run>/`, katalog 0700, pliki 0600.
Surowa odpowiedz jest zapisywana przed walidacja. Nie trafia do commita ani
logow komponentowych. Nieudana walidacja pozostawia checkpoint do analizy
bez regeneracji. Rejestr tokenow i Search dziala niezaleznie od tych plikow.

Pierwszy live przebieg wykonal dokladnie 2 HTTP 200: input 1304/1308,
output 602/919, thinking brak pola. Nie zwrocono metadanych Search;
model dodatkowo opisal sobote jako dzien sesji ETF. Pierwotny raport testowy
zostal wyslany jako 1 czesc, potem wyslano sprostowanie. Dwie notatki i digest
oznaczono `failed`, zachowujac oryginalna tresc i historyczny `sent` dla audytu;
repozytorium wyklucza je z kolejnych syntez. Nowa bramka odrzucila obie
zachowane odpowiedzi offline. Nie wykonywano dodatkowych wywolan Gemini.
Zachowane rezerwacje Search: 32 + 32, stan budzetu 59 -> 123/4000.
Wynik: mechanika dziala, jakosc/research NIEZALICZONE; nie uruchamiac schedulera.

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
- Cel: jedna wiadomość do **3500 jednostek UTF-16** po renderowaniu. Maksymalnie dwie, każda do 3500; to margines poniżej limitu Telegrama 4096. Pydantic ogranicza długość tekstu, ale adapter musi osobno policzyć UTF-16, zwłaszcza emoji.
- Jeśli treść nie mieści się w limicie: najpierw skróć mniej istotne interpretacje; nie usuwaj czasu danych ani ostrzeżeń. Dziel tylko na granicach sekcji, oznacz `1/2`, `2/2`; nadal licz długość z tym oznaczeniem.
- MVP: zwykły tekst bez `parse_mode`. W późniejszym HTML/Markdown adapter musi escapować niezaufaną treść, nie wykonywać formatowania zaproponowanego przez model.
- Zwięzłe odwołania źródłowe i daty; linki wyłącznie ze zweryfikowanych metadanych dostawcy, nie wymyślone przez LLM.

## Braki danych, awarie i niepewność

| Sytuacja | Zachowanie |
|---|---|
| Brak portfela/składu ETF | Raport z watchlisty lub ogólny, jawnie bez personalizacji/bez pełnego pokrycia |
| Awaria jednego źródła | `partial`; ostatnie poprawne dane tylko z datą i oznaczeniem nieaktualności |
| Brak wydarzeń | „Nie znaleziono wydarzeń w dostępnych źródłach”, nie „nic się nie wydarzyło” |
| Timeout/błędna struktura LLM | `fallback`: szablon wczoraj/dziś z faktami, źródłami i brakami; bez interpretacji wpływu |
| Brak danych rynkowych | `fallback`: krótki komunikat o niedostępności danych, bez zmyślonych wydarzeń |
| Brak/wygaśnięcie pamięci | Bez porównania historycznego; nie odtwarzaj wcześniejszych tez z modelu |
| Błąd Telegrama | Ograniczone retry zapisanej treści; błąd dostarczenia nie jest sukcesem raportu |

Każdy fakt ma źródło i czas; `data_as_of` nie gwarantuje, że wszystkie dane są równie świeże. Progi aktualności zależą od typu źródła (np. dzienny skład ETF vs kalendarz wyników), są konfigurowane poza LLM. Interpretacje używają „może”, wskazują założenia i luki. Sprzeczne źródła pozostają oznaczone jako sprzeczne; ocena modelu nie rozstrzyga faktów.

## Kryteria przyszłego wdrożenia

Testy implementacji powinny objąć zmianę czasu, opublikowane vs zaplanowane wyniki, niepełny skład ETF, obce/wygasłe tezy, awarię LLM, brak źródeł, UTF-16 oraz retry bez ponownej generacji. Obecne testy szkieletu sprawdzają tylko DTO i jawny brak implementacji.
