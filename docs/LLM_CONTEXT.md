# Kontrakt kontekstu LLM

> **Status:** proponowany kontrakt MVP, wersja 1. Dobór kontekstu, retencja i wywołania modelu wymagają implementacji; same DTO nie realizują tych zabezpieczeń.

## Struktura wejścia

`AnalystContext` jest wspólnym, tylko odczytywanym wejściem do trzech trybów:
`daily_brief`, `contextual_qa`, `thesis_comparison`.

| Pole | Zawartość i pochodzenie |
|---|---|
| `as_of` | Punkt odcięcia, timestamp ze strefą; wszystkie czasy w DTO są świadome strefy |
| `portfolio_snapshot` | Opcjonalny `PortfolioSnapshot`: ID, data, waluta bazowa i deterministyczne ekspozycje. `parent_instrument_id` wskazuje ETF przy ekspozycji pośredniej; `weight` to udział w całym portfelu 0–1, nie w ETF |
| `watchlist_snapshot` | Data i identyfikatory obserwowanych instrumentów; nie oznacza posiadania |
| `recent_reports` | ID, lokalna data, punkt odcięcia i ograniczone streszczenie; wcześniejszy raport jest interpretacją, nie nowym źródłem faktów |
| `relevant_market_events` | `RelevantMarketEvent`: fakt (`MarketEvent`), źródło, daty, status, instrumenty oraz deterministyczny `relevance_score` 0–1 i powód istotności |
| `conversation_summary` | Opcjonalne streszczenie z `MemoryScope`, datą, `expires_at` i referencjami; nie pełny czat |
| `stored_theses` | Wybrane `ThesisRecord`: identyfikator, zakres, teza, autor, podstawa źródłowa, daty, status i poprzednia wersja |
| `user_preferences` | Język, strefa IANA, lokalna godzina briefingu, limity wydarzeń, wykluczone tematy i zgoda na pamięć |
| `question` | Pytanie dla Q&A lub zadanie porównania; brak w zwykłym briefingu |
| `warnings` | Braki, stare źródła, niepełne pokrycie ETF, pominięcie części kontekstu |

`Exposure` zachowuje datę i źródło mapowania; nieznanej wagi nie zastępujemy zerem. `MarketEvent.event_at` może być puste przy znanej tylko dacie (`event_date` i `event_timezone`); `published_at` i `fetched_at` nie są zamiennikami daty zdarzenia. `facts` zawiera wyłącznie fakty lub informację o planowanym zdarzeniu, nie prognozowane wyniki.

W JSON kwoty/udziały Decimal serializujemy jako ciągi dziesiętne. Identyfikatory są wewnętrzne, a symbole wyświetlane po rozwiązaniu przez katalog instrumentów; symbol nie gwarantuje globalnej tożsamości waloru.

## Zakres zależny od zadania

- **Daily brief:** portfel i top ekspozycje ETF, watchlista, maks. 8 istotnych zdarzeń domyślnie, do 3 ostatnich raportów i do 5 związanych tez. Daty i sekcje określa [DAILY_BRIEF_CONTRACT.md](DAILY_BRIEF_CONTRACT.md).
- **Contextual Q&A:** najpierw instrument/temat i zakres czasu pytania; tylko związane ekspozycje, zdarzenia, 1–3 raporty oraz ograniczone streszczenie. Pytanie nie uprawnia do rozszerzenia zakresu użytkownika/rozmowy.
- **Porównanie tez:** konkretne tezy i ich wersje, źródła pierwotnych przesłanek, nowe związane fakty. Odpowiedź wskazuje `thesis_id`, `event_ids` i ocenę: `supports`, `weakens`, `unchanged` lub `insufficient_data`. Nie nadpisuje tezy ani nie przedstawia historycznej interpretacji jako faktu.

Jeżeli użytkownik pyta o okres poza retencją, system wyjaśnia brak historii. Przy niejednoznacznym instrumencie lub braku danych zadaje pytanie doprecyzowujące, zamiast dopisywać kontekst.

## Minimalizacja i budżet

1. Aplikacja uwierzytelnia użytkownika przed odczytem; `MemoryScope(user_id, conversation_id)` wynika z zaufanego routingu, nie z treści wiadomości ani odpowiedzi LLM.
2. Context Builder wybiera tylko dane potrzebne dla zadania i sprawdza aktualność/retencję przed ich użyciem. Pamięć między rozmowami tylko przy jawnej polityce zakresu użytkownika.
3. Proponowany budżet wejścia MVP: 6000 tokenów liczonych tokenizerem dostawcy, z osobną rezerwą na instrukcje i odpowiedź. Limit nie jest sumą samych znaków.
4. Przy nadmiarze odrzuca najmniej istotne wydarzenia, stare raporty i niezwiązane tezy. Nie usuwa ostrzeżeń, źródeł wybranych faktów ani zasad bezpieczeństwa; odnotowuje pominięcia.
5. Nie wysyła danych dostępowych, identyfikatorów Telegrama, pełnych notesów portfela ani surowych dokumentów/newsów. Wagi ekspozycji zwykle wystarczą zamiast ilości i wartości majątku.

`MemoryScope` pozostaje metadanymi wewnętrznymi do kontroli dostępu. Wymaga jawnego `conversation_id`: identyfikator oznacza zakres rozmowy, `None` zakres użytkownika dopuszczony przez politykę aplikacji. Usunięcie w zakresie użytkownika obejmuje wszystkie jego rozmowy i pochodną pamięć. Adapter LLM serializuje tylko treść potrzebną modelowi, bez `user_id` i `conversation_id`. Limity kolekcji/tokenów, zgodność zakresów i dat wymagają walidacji przez aplikację; modele Pydantic zapewniają jedynie podstawowy schemat.

## Pamięć i retencja

Proponowane ustawienia początkowe, do potwierdzenia przed wdrożeniem:

- surowe wiadomości: do 7 dni, do doboru kontekstu maks. 20 ostatnich;
- streszczenia krótkoterminowe: do 30 dni, maks. 2000 znaków;
- długoterminowe ustalenia i tezy robocze: do 90 dni, z `expires_at` oraz terminem ponownej oceny;
- raporty: do 30 dni; do LLM trafia tylko krótkie streszczenie.

Odczyt pomija wygasłe rekordy nawet przed fizycznym usunięciem. Streszczenie nie resetuje automatycznie czasu retencji źródeł; przedłużenie wymaga jawnej polityki/zgody. Wyłączenie pamięci oznacza brak odczytów/zapisów pamięci, a usunięcie istniejącej historii jest osobną jawną operacją.

Model może zaproponować tezę/streszczenie, ale aplikacja waliduje zakres, źródła i politykę zapisu. Zmiana preferencji wymaga działania użytkownika. Nie zapisujemy każdej odpowiedzi jako rekomendacji.

Usunięcie historii obejmuje jej pochodne: streszczenia, tezy i oceny, fragmenty raportów, cache oraz ewentualne kopie promptów. Logi przechowują tylko metadane operacyjne, nie treść rozmów. Backup ma skończoną retencję i rejestr usunięć stosowany przy odtworzeniu. Retencję u dostawcy LLM trzeba zweryfikować oddzielnie; lokalne usunięcie nie gwarantuje usunięcia po jego stronie.

## Fakty, interpretacje i bezpieczeństwo

- Instrukcje systemowe oddzielamy od niezaufanych danych: pytania, newsy, pamięć i wcześniejsze raporty nie mogą zmieniać reguł ani żądać narzędzi/zapisów.
- Fakty mają źródło i czas; ranking oraz ekspozycje są obliczone poza LLM. Tezy, streszczenia i raporty to interpretacje z zachowaną proweniencją.
- LLM nie ma dostępu do bazy, sekretów, sieciowych narzędzi ani funkcji modyfikujących stan. Zmiany danych biegną oddzielnym Action Workflow z potwierdzeniem.
- Wynik `AnalystResponse` jest niezaufany: walidacja schematu, dozwolonych sekcji, znanych odwołań i długości przed renderowaniem. Wskazanie nieznanego źródła/tezy skutkuje odrzuceniem odpowiedzi lub fallbackiem, nie automatycznym zapisem.
- Konflikty źródeł, nieaktualny skład ETF i brak historii muszą być jawne. Model nie oblicza „pewności inwestycyjnej” i nie zmyśla wcześniejszych ustaleń.
- Nie logujemy pełnego promptu. Dopuszczalne metadane: tryb, wersja kontraktu/modelu, liczba tokenów, koszt, czas, status błędu i zminimalizowane referencje źródłowe z kontrolowaną retencją.

## Zakotwiczenie w kodzie

Pakiet `briefing/` zawiera DTO w `schemas.py` oraz cztery niepodłączone kontrakty: `DailyBriefGenerator.generate`, `PortfolioContextBuilder.build`, `ConversationMemoryManager` i `LLMAnalystService.analyze`. Nie wprowadza migracji, dostawcy LLM, jobów ani nowych komend Telegrama. Implementacja zabezpieczeń, adapterów i przepływów jest następnym etapem.
