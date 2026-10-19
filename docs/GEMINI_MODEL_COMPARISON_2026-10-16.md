# Gemini 3: porownanie tokenow i Search, 2026-10-16

## Zakres i warunki

Wykonano zatwierdzone 6 wywolan: 3 modele x 2 identyczne pytania.
Wszystkie zwrocily HTTP 200. Bez retry, fallbacku, historii rozmowy
i lokalnego formatowania. Adapter dodawal aktualna date. Google Search
wlaczony; domyslne ustawienia generowania i myslenia, timeout 90 s.
Limit 120 slow byl instrukcja, nie twardym limitem tokenow.
Nie zmieniano produkcyjnej listy modeli ani polityki routingu.
Bot byl zatrzymany na czas pomiaru, potem przywrocony i potwierdzony active.

Projekt: `gen-lang-client-0021067516`.
Wersja modelu zwrocona przez API w kazdym przypadku byla zgodna z zadana.
Data wszystkich wywolan: 16 pazdziernika 2026.
Czas CEST = UTC + 2 godziny; dzien Pacific zaczal sie o 07:00 UTC.

Wspolny prefiks pytan (dokladna tresc wyslana do adaptera):

> Uzyj Google Search do sprawdzenia aktualnych danych. Odpowiedz po polsku
> w najwyzej 120 slowach, podaj daty i zrodla.

- P1: `Dlaczego Nikkei 225 spadal w ostatnim tygodniu?`
- P2: `Jaka jest najnowsza decyzja Europejskiego Banku Centralnego w sprawie stop procentowych? Podaj date decyzji i poziom stopy depozytowej.`

## Wyniki pojedynczych wywolan

Input = `promptTokenCount`, odpowiedz = `candidatesTokenCount`,
myslenie = `thoughtsTokenCount`, razem = `totalTokenCount`.
Search = liczba elementow `groundingMetadata.webSearchQueries`.
Chunks/supports to liczby elementow grounding, nie jednostki billingowe.

| Nr | Model | Pytanie | Start UTC (CEST) | Czas s | Input | Odpowiedz | Myslenie | Razem | Search | Chunks | Supports |
|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | gemini-3.6-flash | P1 | 19:37:54 (21:37:54) | 13.903 | 297 | 355 | 2076 | 2728 | 1 | 3 | 7 |
| 2 | gemini-3.5-flash-lite | P1 | 19:38:23 (21:38:23) | 3.293 | 83 | 351 | brak pola | 434 | 2 | 5 | 7 |
| 3 | gemini-3.1-flash-lite | P1 | 19:38:41 (21:38:41) | 3.179 | 83 | 377 | brak pola | 460 | 3 | 9 | 7 |
| 4 | gemini-3.6-flash | P2 | 19:38:59 (21:38:59) | 8.482 | 335 | 268 | 1126 | 1729 | 3 | 3 | 8 |
| 5 | gemini-3.5-flash-lite | P2 | 19:39:23 (21:39:23) | 2.406 | 101 | 191 | brak pola | 292 | 2 | 4 | 4 |
| 6 | gemini-3.1-flash-lite | P2 | 19:39:40 (21:39:40) | 2.335 | 101 | 244 | brak pola | 345 | 2 | 4 | 6 |

Dla Lite API nie zwrocilo `thoughtsTokenCount`; raportowane total jest
rowne input + odpowiedz. Nie dopisujemy nieobserwowanej wartosci do metadanych.
Roznice input mimo identycznej tresci sa obserwacja API, nie dowodem na
konkretny sposob liczenia wewnetrznych instrukcji lub narzedzi.

## Sumy porownawcze: tylko ten test

| Model | Wywolania | Input | Odpowiedz | Raportowane myslenie | Razem | Search | Sredni czas s |
|---|---:|---:|---:|---|---:|---:|---:|
| gemini-3.6-flash | 2 | 632 | 623 | 3202 | 4457 | 4 | 11.193 |
| gemini-3.5-flash-lite | 2 | 184 | 542 | brak pola | 726 | 4 | 2.850 |
| gemini-3.1-flash-lite | 2 | 184 | 621 | brak pola | 805 | 5 | 2.757 |
| Lacznie | 6 | 1000 | 1786 | 3202 jawnie raportowane | 5988 | 13 | 5.600 |

W tej malej probce 3.5 Flash-Lite zuzywal najmniej tokenow lacznie.
3.1 Flash-Lite byl nieco szybszy, ale uruchomil o jedno wyszukiwanie wiecej.
Nie jest to reprezentatywny benchmark ani porownanie cen: modele moga miec
rozne stawki, a wynik zalezy od pytania i losowosci generowania.
Nie zweryfikowano niezaleznie twierdzen finansowych w odpowiedziach.
Nie zmieniamy automatycznie modelu produkcyjnego na podstawie dwoch prob.

## Dokladne wyszukiwania zwrocone przez API

1. `Nikkei 225 fall October 2026`
2. `Nikkei 225 spadki pazdziernik 2026`; `Nikkei 225 fall October 2026 reason`
3. `why did Nikkei 225 fall week of October 9 2026 to October 16 2026`;
   `Nikkei 225 performance last week October 2026`;
   `dlaczego Nikkei 225 spadał w październiku 2026`
4. `ECB deposit facility rate latest decision 2026`;
   `ECB interest rate decision September 2026`;
   `ECB interest rate decision October 2026`
5. `ECB interest rate decision September 2026 October 2026`;
   `EBC decyzja stopy procentowe 2026`
6. `ECB interest rate decision October 2026`;
   `najnowsza decyzja EBC stopy procentowe październik 2026`

## Odpowiedzi: streszczenia, nie zweryfikowane fakty

- Nr 1: model przypisal tygodniowy spadek Nikkei o 5,37% wyprzedazy AI,
  inflacji USA i drogiej ropie. Wskazal The Japan Times, BBN Times i Morningstar.
- Nr 2: model podal ok. 5,4% spadku, problemy finansowania AI i odczyt CPI.
  Wskazal The Japan Times, Invezz i Forex Club. Tekst zawieral niezreczne
  sformulowania i niejednoznaczny opis inflacji.
- Nr 3: model wymienil technologie, inflacje i rope; podal dzienny spadek
  4,9% 15 pazdziernika. Wskazal Investing.com, The Japan Times i Invezz.
- Nr 4: model wskazal decyzje EBC z 10 wrzesnia 2026, podwyzke o 25 pb
  i stope depozytowa 2,50%; jako zrodlo podal EBC.
- Nr 5: model podal te same date, podwyzke i stope, wskazujac ECB / Bank.pl.
- Nr 6: model podal te same date, podwyzke i stope; widoczna odpowiedz
  konczyla sie pustym naglowkiem "Zrodla:", mimo obecnych metadanych grounding.

Pelne odpowiedzi i surowe metadane zapisano prywatnie na Pi poza repozytorium:
`~/.local/state/eclipsis/gemini3-comparison-20261016T193644Z/`.
Kopia znajduje sie w artefaktach sesji. Nie sa to tresci potwierdzone przez
operatora; ponowne generowanie moze zwrocic inne wyniki.

## Liczniki Monitoring i lokalne

Odczyty przez ADC/curl, z paginacja, od polnocy Pacific do chwili pomiaru.
Przed: 19:37:54 UTC. Po: 19:42:44 UTC, ok. 181 s po ostatniej odpowiedzi.

| Licznik | Przed | Po | Przyrost |
|---|---:|---:|---:|
| Lokalny licznik wszystkich prob Gemini | 4 | 10 | 6 |
| Search DELTA, model gemini-3 | 1 | 7 | 6 |
| Generation DELTA, gemini-3.6-flash | 1 | 3 | 2 |
| Generation DELTA, gemini-3.5-flash-lite | brak serii | 2 | 2 nowe |
| Generation DELTA, gemini-3.1-flash-lite | brak serii | 2 | 2 nowe |
| Runtime Search project | 1 | 4 | 3 widoczne |
| Runtime Search project/user | 1 | 4 | 3 widoczne |

Runtime nie odzwierciedlal jeszcze wszystkich szesciu prob w ostatnim
odczycie. Nie interpretujemy tego jako utraty danych ani innej taryfy:
mozliwe jest opoznienie publikacji. Project i project/user to osobne widoki,
nie sumujemy ich. Search DELTA liczy w tej probie 6 zadan, podczas gdy
odpowiedzi zawieraja 13 zapytan wyszukiwarki.

## Jutro: porownanie z billingiem

Stan podany przez operatora przed dzisiejszymi udanymi testami:
SKU `7166-DCCD-7D46` ("Generate content search query gemini 3 free"):
13 jednostek, wszystkie z 15 pazdziernika. Wczesniej widoczne tokeny 3.6:
input 1460, output 10962. To odczyt operatora, nie eksport billingowy.

Dzisiejszy wczesniejszy pojedynczy test o 19:10 UTC (21:10 CEST):
3.6 Flash, input 318, odpowiedz 302, myslenie 1470, razem 2090,
2 wyszukiwania. Trzy odrzucone proby modeli 2.5 nie zwrocily usageMetadata.

| Zakres udanych testow 16 pazdziernika | Input | Odpowiedz | Myslenie jawne | Razem | Search |
|---|---:|---:|---:|---:|---:|
| 3.6 Flash: wczesniejszy test + dwa obecne | 950 | 925 | 4672 | 6547 | 6 |
| 3.5 Flash-Lite: dwa obecne | 184 | 542 | brak pola | 726 | 4 |
| 3.1 Flash-Lite: dwa obecne | 184 | 621 | brak pola | 805 | 5 |
| Suma dzisiejszych 7 udanych wywolan | 1318 | 2088 | 4672 | 8078 | 15 |

Lista porownania na 17 pazdziernika:

1. Ten sam projekt, zakres 15-16 pazdziernika, grupowanie po SKU; sprawdzic
   tez osobno 16 pazdziernika i strefe czasowa raportu.
2. Search free: hipoteza 13 historycznych + 15 dzisiejszych = **28** jednostek.
   Dla samego testu szesciu wywolan przyrost wynosi **13** wedlug metadanych.
   To prognoza do weryfikacji, nie saldo zwrocone przez API ani dowod faktury.
3. Sprawdzic tez platny SKU Search, nie tylko free.
4. Porownac input i output osobno dla kazdego modelu; nie sumowac tokenow
   roznych modeli jako wspolnej pozycji cenowej.
5. Jesli billing wlicza myslenie do output, kandydat do porownania dla
   dzisiejszego 3.6 to **5597** (925 + 4672) output i **950** input.
   Dla Lite: odpowiednio 542/184 i 621/184.
6. Przy niezmienionym zakresie i bez innego uzycia historyczne 3.6 SKU moglyby
   pokazac input **2410** (1460 + 950) i output **16559** (10962 + 5597).
   To warunkowe przewidywanie; jednostki, korekty i opoznienia trzeba sprawdzic.
7. Brak aktualizacji nie oznacza darmowego wywolania. Zapisac czas odczytu,
   ilosc, jednostke i koszt kazdego SKU; nowe aski po tym tescie trzeba doliczyc.

Eksport BigQuery nie byl wlaczany. Nie wysylano testowych wiadomosci Telegram;
wywolania szly bezposrednio przez ten sam adapter i licznik co bot.

## Druga seria: 3.8 Flash, Pro Preview i Flash Preview

Na dodatkowe polecenie operatora wykonano kolejne 6 wywolan:
po dwa na `gemini-3.8-flash`, `gemini-3.1-pro-preview`,
`gemini-3-flash-preview`. Te same P1/P2, prefiks, adapter, data,
Google Search i domyslne generowanie; timeout 90 s.
Wszystkie HTTP 200, wersje odpowiedzi zgodne z zadanymi modelami.
Bez retry/fallbacku; produkcyjna konfiguracja bez zmian.
Bot przywrocony i potwierdzony active.

### Pojedyncze wyniki drugiej serii

| Nr | Model | Pytanie | Start UTC (CEST) | Czas s | Input | Odpowiedz | Myslenie | Razem | Search | Chunks | Supports |
|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| B1 | gemini-3.8-flash | P1 | 19:59:06 (21:59:06) | 9.848 | 281 | 415 | 567 | 1263 | 2 | 9 | 9 |
| B2 | gemini-3.1-pro-preview | P1 | 19:59:31 (21:59:31) | 25.529 | 317 | 376 | 2487 | 3180 | 2 | 3 | 9 |
| B3 | gemini-3-flash-preview | P1 | 20:00:11 (22:00:11) | 12.542 | 792 | 277 | 1884 | 2953 | 3 | 4 | 6 |
| B4 | gemini-3.8-flash | P2 | 20:00:39 (22:00:39) | 10.249 | 284 | 309 | 738 | 1331 | 2 | 6 | 7 |
| B5 | gemini-3.1-pro-preview | P2 | 20:01:04 (22:01:04) | 22.424 | 376 | 365 | 2389 | 3130 | 3 | 9 | 11 |
| B6 | gemini-3-flash-preview | P2 | 20:01:41 (22:01:41) | 12.177 | 747 | 267 | 1711 | 2725 | 3 | 10 | 8 |

### Sumy i porownanie wszystkich szesciu modeli

Kazdy wiersz ponizej obejmuje tylko dwa porownawcze pytania danego modelu,
bez wczesniejszego pojedynczego testu 3.6.

| Model | Input | Odpowiedz | Myslenie | Razem | Search | Sredni czas s |
|---|---:|---:|---|---:|---:|---:|
| gemini-3.5-flash-lite | 184 | 542 | brak pola | 726 | 4 | 2.850 |
| gemini-3.1-flash-lite | 184 | 621 | brak pola | 805 | 5 | 2.757 |
| gemini-3.8-flash | 565 | 724 | 1305 | 2594 | 4 | 10.049 |
| gemini-3.6-flash | 632 | 623 | 3202 | 4457 | 4 | 11.193 |
| gemini-3-flash-preview | 1539 | 544 | 3595 | 5678 | 6 | 12.360 |
| gemini-3.1-pro-preview | 693 | 741 | 4876 | 6310 | 5 | 23.977 |

Druga seria: input 2797, odpowiedz 2009, myslenie 9776,
razem **14582 tokeny**, **15 wyszukiwan**.
W tej probce Lite nadal wygrywaja liczba tokenow i czasem; sposrod pozostalych
3.8 Flash mial najmniej tokenow. Nie jest to ranking kosztu pienieznego ani
zweryfikowanej jakosci; nie zmierzono stawek billingowych i poprawnosci faktow.
Kolejnosc prob byla stala, a nie losowana; po dwa pytania nie wystarczaja
do wnioskow statystycznych.

### Wyszukiwania drugiej serii

- B1: `Nikkei 225 why falling this week`; `Nikkei 225 news`.
- B2: `"Nikkei 225" fall October 2026`; `"Nikkei 225" drop October 2026`.
- B3: `Nikkei 225 index news October 16 2026`;
  `Nikkei 225 performance last week October 2026 reasons`;
  `Nikkei 225 fall reasons October 2026`.
- B4: `decyzja EBC stopy procentowe stopa depozytowa najnowsza`;
  `ECB interest rate decision latest deposit facility rate`.
- B5: `European Central Bank deposit rate October 2026`;
  `EBC stopy procentowe październik 2026`;
  `"ECB interest rate decision" October 2026`.
- B6: `ECB interest rate decision October 2026`;
  `decyzja EBC stopy procentowe październik 2026`;
  `ECB deposit facility rate October 2026`.

Pelne odpowiedzi i metadane drugiej serii zachowano prywatnie:
`~/.local/state/eclipsis/gemini3-comparison-20261016T195756Z/`
oraz kopia w artefaktach sesji. Brak niezaleznej weryfikacji finansowych
twierdzen modeli; metadane grounding same nie dowodza poprawnosci odpowiedzi.

### Monitoring drugiej serii

Baseline przed pierwszym wywolaniem; odczyt po o 20:04:55 UTC,
okolo 181 s po ostatniej odpowiedzi. To samo okno dzienne Pacific.

| Licznik | Przed | Po | Przyrost |
|---|---:|---:|---:|
| Lokalny licznik prob | 10 | 16 | 6 |
| Search DELTA, gemini-3 | 7 | 13 | 6 |
| Generation, gemini-3.8-flash | brak serii | 2 | 2 nowe |
| Generation, gemini-3.1-pro | brak serii | 2 | 2 nowe |
| Generation, gemini-3-flash | brak serii | 2 | 2 nowe |
| Runtime Search project | 7 | 11 | 4 widoczne |
| Runtime Search project/user | 7 | 11 | 4 widoczne |

Monitoring upraszcza etykiety Preview do `gemini-3.1-pro` i `gemini-3-flash`;
odpowiedzi generateContent podaly pelne wersje z `-preview`.
Runtime nadal byl niepelny w chwili odczytu; nie sumujemy jego dwoch widokow.

### Zaktualizowana checklista billingowa po obu seriach

Ponizsze sumy zastepuja wczesniejsza prognoze **28**; tamta dotyczyla
wylacznie stanu przed druga seria.

- Dzis: **13 udanych wywolan** (1 wczesniejsze + 6 + 6), **30 wyszukiwan**
  wedlug odpowiedzi, **22660 tokenow** lacznie.
- Input dzis: **4115**; widoczna odpowiedz **4097**; jawnie raportowane
  myslenie **14448**. Odrzucone proby 2.5 nie mialy usageMetadata.
- Hipoteza Search free dla zakresu 15-16 pazdziernika:
  **13 historycznych + 30 dzisiejszych = 43**.
  To nie potwierdzony odczyt billingu; sprawdzic tez platny SKU i opoznienie.
- Dodatkowe pozycje tokenowe do uzgodnienia w billingu (input / odpowiedz +
  myslenie, jesli billing grupuje je jako output):
  - 3.8 Flash: **565 / 2029**.
  - 3.1 Pro Preview: **693 / 5617**.
  - 3 Flash Preview: **1539 / 4139**.
- Wczesniejsze liczby dla 3.6 i obu Lite pozostaja bez zmian.
- Lokalny licznik **16** obejmuje 13 udanych wywolan i 3 odrzucone proby 2.5.
  Dzisiejszy Search Monitoring **13** to liczba zadan z Search, nie 30
  wyszukiwan ani prognozowane 43 jednostki lacznego billingu.

## Uzgodnienie z billingiem operatora, 2026-10-17

CSV obejmuje 15 i 16 pazdziernika, nie listopada. Wszystkie pozycje tokenowe
16 pazdziernika odpowiadaja zapisanym wywolaniom, lacznie z wczesniejszym
pojedynczym testem 3.6. Koszty ponizej to suma input i output przed zaokragleniem.

| Model | Input repo / billing | Odpowiedz | Myslenie | Output billing | Koszt PLN |
|---|---:|---:|---:|---:|---:|
| 3.1 Flash-Lite | 184 / 184 | 621 | brak pola | 621 | 0.003755 |
| 3.5 Flash-Lite | 184 / 184 | 542 | brak pola | 542 | 0.005418 |
| 3.8 Flash | 565 / 565 | 724 | 1305 | 2029 | 0.030863 |
| 3 Flash Preview | 1539 / 1539 | 544 | 3595 | 4139 | 0.050668 |
| 3.6 Flash (3 wywolania) | 950 / 950 | 925 | 4672 | 5597 | 0.083386 |
| 3.1 Pro Preview | 693 / 693 | 741 | 4876 | 5617 | 0.264327 |
| Suma | 4115 / 4115 | 4097 | 14448 jawnie | 18545 | 0.438417 |

W tej probce output billing = widoczna odpowiedz + raportowane myslenie.
Dla Lite sama odpowiedz odpowiada billingowi; brak pola nie jest osobnym
pomiarem zerowego myslenia. Koszt 15 pazdziernika to 0.162161 PLN;
lacznie 0.600578 PLN, po zaokragleniu 0.60 PLN. Brak rabatow i podatku w CSV.
Historyczne 3.6 input/output 1460/10962 zgadzaja sie z zapisanym baseline,
nie sa niezaleznym odtworzeniem wszystkich metadanych tamtego dnia.

| Search free SKU 7166-DCCD-7D46 | Repo | Billing | Roznica |
|---|---:|---:|---:|
| 15 pazdziernika (baseline operatora) | 13 | 13 | 0 |
| 16 pazdziernika (metadane testow) | 30 | 36 | +6 |
| Razem | 43 | 49 | +6 |

Nie wyjasniono dodatkowych 6 jednostek. Nie przypisujemy ich automatycznie
odrzuconym 2.5 ani nowym generacjom. CSV pokazuje koszt Search 0 PLN;
nie potwierdza ogolnej ceny ani stalego darmowego allowance. Monitoring
16 pazdziernika mial 13 zadan z Search; nie jest to 30 ani 36 queries.

Decyzja operatora: odrzucamy 3.5 Flash-Lite ze wzgledu na oceniona jakosc.
Wybieramy tylko **3.1 Flash-Lite jako primary** i **3.8 Flash jako fallback**.
Dla dwoch porownawczych pytan 3.8 kosztowal ok. 8.22 razy wiecej niz 3.1 Lite.
To mala probka i ocena operatora, nie niezalezny benchmark poprawnosci.
Wdrozenie telemetrii i ochronnego budzetu: [LLM_ARCHITECTURE.md](LLM_ARCHITECTURE.md).

## Wymiana Bielika na oficjalnego Qwena, 2026-10-19

Operator zatwierdzil instalacje innego modelu oraz, po testach, skrocenie
promptu i commit/push/CI. Pi ma3.7GiB RAM, poczatkowo1.2GiB dostepne.
Oficjalny qwen2.5:1.5b Q4_K_M986MB odpowiedzial na minimalne powiedz ok
tekstem Ok, czemu?;11.374s lacznie z ladowaniem5.174s. Pelny stary prompt
IntentParser nadal przekraczal120s, mimo niepustej odpowiedzi prostej.

Sprawdzono tez oficjalny0.5b398MB/runtime484MB: zadania ukonczone, ale
niepoprawna semantyka i schema (pomylona watchlista z portfolio, przekrecony
ticker, brak ceny). Nie wybrano tego wariantu. Dla1.5b skrocono prompt,
zostawiono ActionPlan/prepare_plan/potwierdzenia i wlaczono natywne format=json
wylacznie dla interpretera Ollamy. Bez tego model opakowywal JSON Markdownem.

Ostatnie trzy proby izolowanego kandydata1.5b: remove-original54.851s,
add-etf29.080s, portfolio-details33.746s;3/3 poprawny JSON, schema i semantyka.
Nie wykonano zadnej zaproponowanej operacji. Regresja lokalna862passed,
1deselected Windows newline; exact diff w worktree na Pi863passed.
Backup pomijany w obu zestawach. Bez Gemini we wszystkich probach lokalnych.

Runtime commit23de89a wdrozony przez CI39243806585, SUCCESS11:22:16Z.
Bot active i efektywny OLLAMA_MODEL=qwen2.5:1.5b, zarzadzany drop-in93.
Prywatny plik srodowiska zaktualizowany tylko w kluczu modelu z zachowaniem
reszty i uprawnien; prywatna kopia nie trafila do repozytorium.
Usunieto Bielika i utworzony w tym tescie wariant0.5b; zostal tylko1.5b.
Dostepna pamiec1.9GiB. Po wdrozeniu faktyczna llm_factory(ollama,json_output=True)
zwrocila poprawny plan dla usun z watchlisty BSP w82.414s. Brak zmian
danych aplikacji i zdarzen Gemini. To nie jest dowod ogolnej jakosci lub
responsywnosci: trzy proby i jeden smoke, swobodny NL pozostaje wolny.
Komenda usun z watchlisty BSP ma tez lokalny regex i nie musi wywolywac LLM.

Prywatne artefakty pod ~/.local/state/eclipsis/model-replacement/:
qwen-swap-20261019T104627203137Z (1.5b stary prompt),
qwen-swap-20261019T105055763342Z (0.5b),
qwen-swap-20261019T105845743352Z (krotki prompt bez JSON),
qwen-swap-20261019T110258194655Z (wybrany kandydat i weryfikacja wdrozenia).
Usunieto tymczasowy worktree; nie dodano startup preload ani zmian keep_alive.

## Bielik: minimalne powiedz ok i tryb raw, 2026-10-19

Na polecenie operatora wyslano bezposrednio do Ollamy dwa osobno zatwierdzone
requesty /api/generate, oba na juz zaladowanym modelu
`SpeakLeash/bielik-1.5b-v3.0-instruct:Q8_0`. Bez system promptu aplikacji,
options, num_predict, zmian modelu/szablonu lub Gemini. Wspolne body:
`{"model":"SpeakLeash/bielik-1.5b-v3.0-instruct:Q8_0","prompt":"powiedz ok","stream":false}`.

- Domyslny tryb, 10:32:41Z: HTTP200, response pusty, done=true,
  done_reason=stop. Czas10.391701662s, load4.716968ms,
  prompt_eval_count66/cached28, eval_count10. Pelny request nie zawieral raw.
- Dodatkowe raw=true, 10:36:04Z: HTTP500,
  `{"error":"prediction aborted, token repeat limit reached"}`.
  To jedyna celowa zmiana w body; odziedziczonych parametrow stop nie zmieniano.
  Log ollama.service: task.n_tokens4, generowanie okolo1.9tokena/s,
  n_gen130 przed przerwaniem; zadanie trwalo okolo1m9s, runner wrocil do idle.

Wniosek: pustej odpowiedzi nie usuwa nasz parser, bo wystepuje bezposrednio
w odpowiedzi Ollamy. Samo raw=true nie naprawia generowania. Nie ustalono
przyczyny zapetlenia; plain prompt w raw nie zapewnia natywnego formatu
rozmowy, a parametry stop nadal pochodza z modelu. Nie dowodzi to uszkodzonych
wag ani nie rozstrzyga zgodnosci template. Nastepna proba powinna korzystac
ze zweryfikowanego formatu modelu, nie z kolejnych losowych zmian parametrow.
W obu probach brak wywolan Gemini, modyfikacji katalogu/list, wysylek Telegram
i trwalej zmiany konfiguracji. Wyniki surowe odczytano z curl/journalu;
nie wykonywano automatycznego retry po HTTP500.

## Bielik: jawny preload i rozgrzewka, 2026-10-19

Po uwadze operatora o zimnym starcie powtorzono wylacznie przygotowanie
Bielika, bez Gemini. Cel: osobno zaladowac model, potwierdzic rezydencje
przez /api/ps i uzyskac krotka odpowiedz przed powtorzeniem 12 komend.
Nie oceniano jakosci ani szybkosci gotowego interpretera na podstawie cold start.
Brak zmian konfiguracji, restartu, instalacji lub zmiany modelu i danych bota.

Stan poczatkowy: model niezaladowany. Jawny pusty request /api/generate
z keep_alive15m zaladowal Bielika w41.472s; /api/ps potwierdzil model,
rozmiar1904927046bajtow, size_vram0 i context_length4096.
Pierwsza rozgrzewka `Napisz tylko slowo OK.` miala zbyt niski limit8tokenow:
13.803s,71tokenow wejscia,8generowanych, response pusty, done_reason=length.
To nie jest miarodajny dowod niezdolnosci modelu do odpowiedzi.

W drugiej, osobno zapisanej probie model byl juz zaladowany. Preload0.344s,
rozgrzewka z limitem64tokenow trwala4.853s. Faktyczne load_duration4.739ms,
prompt_eval_count71/cached70, prompt_eval_duration0.500267s,
eval_count10/eval_duration4.273572s. Odpowiedz nadal pusta, lecz tym razem
done=true/done_reason=stop, NIE length. Rezydencje potwierdzono po obu fazach.
Kontrola gotowosci zatrzymala benchmark przed pierwsza mierzona komenda.
Nie ma nowego wyniku 0/12: nie wykonano zadnej z 12 komend.

Odczyt /api/show bez generowania: template zaczyna sie od <s>, uzywa
start_header_id/end_header_id/eot_id i ma stop na kazdym z tych znacznikow;
temperature0.1. Tokenizer ma add_bos_token=true, BOSid1/EOSid4. Wczesniejszy
log ostrzegal o podwojnym BOS. To podejrzenie problemu szablonu/stop tokenow,
nie potwierdzona przyczyna pustej odpowiedzi. Proba odczytu oryginalnego
tokenizer_config z HF zwrocila401; zgodnosci z konfiguracja autorow nie
potwierdzono. Nie zmieniano template ani parametrow produkcyjnego modelu.

Tymczasowe keep_alive15m dotyczylo requestow testu. W finally wyslano pusty
request bez override keep_alive, bez trwawej zmiany plikow/uslug; koncowe
expires_at12:40:10CEST zapisane w artefaktach. Model pozostal zaladowany.
Gemini_calls0, liczba zdarzen Gemini39 i dzienny licznik17 bez zmian.
Fingerprint portfolio/watchlisty i liczba briefingow14/maxid14 bez zmian.
Wniosek: samo zaladowanie zostalo zweryfikowane; gotowosci do poprawnej
odpowiedzi nie udalo sie potwierdzic. Najpierw zweryfikowac lokalna integracje
modelu i szablon, potem ponawiac porownanie interpretera. Wczesniejsza
rekomendacja zastapienia Bielika na podstawie timeoutow byla przedwczesna.

Prywatne artefakty:
`~/.local/state/eclipsis/bielik-warm-probe/bielik-warm-20261019T102235326165Z/`
oraz `bielik-warm-20261019T102456750244Z/` w tym samym katalogu nadrzednym.
Zawieraja plan, preload, warmup, restore, summary i model-inspection.json
(w drugiej probie). Nie wykonano kolejnych generacji po inspekcji metadanych.

## Interpreter intencji: Bielik vs Gemini bez Search, 2026-10-19

Na polecenie operatora przygotowano 12 polecen z oczekiwanymi planami:
warianty usuwania BSP/VWCE.DE, dodawanie do obserwowanych po symbolu i nazwie,
portfolio z iloscia/cena, usuniecie calej pozycji, brak danych i dwa dzialania.
Celowo pominieto regexy i wykonawce akcji. Oba modele otrzymaly aktualny
prompt IntentParser (2248 znakow) i to samo polecenie; adaptery zachowaly swoje
zwykle opakowanie tekstu. To porownanie dostepnych adapterow, nie izolowany
ranking samych wag modeli. Brak zmian portfolio/watchlisty/briefingow i wysylek.

Ollama: `SpeakLeash/bielik-1.5b-v3.0-instruct:Q8_0`, produkcyjny timeout120s,
health200, na poczatku brak zaladowanego modelu. Pierwsze dwa polecenia:
`usun z watchlisty BSP` oraz `Z watchlisty prosze usun BSP.`. Oba zakonczone
ServiceTimeoutError po 120.399 i 120.233 s. Bezpiecznik przerwal dalsze
generacje lokalne: pozostale10 pominiete. Nie oceniamy ich jako bledow modelu.
Log ollama.service: zimny start llama-server42.09s; wejscia1276/1279tokenow,
przerwane przetwarzanie na512/1024tokenach po anulowaniu klienta. Nie uzyskano
odpowiedzi, wiec test nie mierzy rozumienia Bielika. Drugie zadanie korzystalo
z cache512tokenow, ale rowniez nie ukonczylo przetwarzania wejscia.
Log ostrzegal tez o podwojnym BOS; jego wplywu nie izolowano ani nie naprawiano.

Gemini: `gemini-3.1-flash-lite`, timeout30s, Search/routing wylaczone jedynie
w procesie testu. Normalny adapter Gemini z instrukcjami IntentParser, bez
wymuszenia response schema w HTTP. Hook sprawdzal brak tools w requestach.
Dokladnie12 HTTP200, bez retry/fallbacku. Wszystkie12 odpowiedzi to poprawny
JSON zgodny z ActionPlan; 9/12 przeszlo dodatkowo pelna ocene semantyki,
symbolu, progu pewnosci i sciezek missing_fields. Mediana1.039s,
zakres0.843-1.876s. Pierwotna komenda BSP poprawna w1.876s.

Trzy odstepstwa od scislego kontraktu:

- `Dopisz VWCE.DE do obserwowanych.`: prawidlowe instrument_query VWCE.DE,
  ale symbol VWCE bez sufiksu. Istniejacy resolver odrzucil rozbieznosc.
- `Dodaj bending spoons do obserwowanych.`: prawidlowy typ i nazwa, lecz
  confidence0 i missing_fields=[symbol]. Zbedna odmowa przed lokalnym
  mapowaniem nazwy; niski prog pewnosci zostal prawidlowo zablokowany.
- `Dodaj PZU do portfela.`: poprawnie brak ilosci/ceny/waluty, lecz
  missing_fields bez wymaganych sciezek actions[0].*. To odstepstwo formalne,
  nie wymyslenie danych; runtime prawidlowo poprosil o brakujaca ilosc/cene.

Offline wykonano prepare_plan na wszystkich zapisanych odpowiedziach i
fikcyjnym katalogu:9 gotowych planow przyjetych do propozycji,3 powyzsze
zatrzymane doprecyzowaniem. Samo prepare_plan niczego nie zapisuje i nadal
wymagaloby potwierdzenia. To mala pozytywna probka; nie testowano odpornosci
na prompt injection ani wszystkich blednych i nieobslugiwanych polecen.

Ledger:12 success/HTTP200, purpose `intent_parse`, search_enabled=false,
search_units=0. Dzienny licznik5->17; budzet Search pozostal70/4000
(19metadane+51szacowane), pozostalo3930. Tokeny input9154/output970/total10124;
to nie koszt pieniezny. Fingerprint memberships i liczniki briefingow bez zmian.

Wniosek: obecna lokalna konfiguracja nie daje responsywnego interpretera dla
tego promptu; nie udowodniono slabej jakosci odpowiedzi Bielika. Gemini jest
kandydatem na glowny interpreter NL albo fallback po krotkim limicie, nie po
120s. Przed integracja doprecyzowac, ze symbol ustala resolver, confidence
dotyczy intencji, a missing_fields ma ustalony format. Nie wdrozono adaptera
cloudowego w fabryce lokalnych LLM ani nie zmieniano konfiguracji bota.

Prywatne artefakty: `~/.local/state/eclipsis/intent-model-probe/intent-probe-20261019T100803895824Z/`.
Plan, surowe odpowiedzi, oceny, podsumowanie i guards.json zachowane.
Tryb execute jest jednokrotny; guards jest offline, bez nowych generacji.

## Identyczny prompt daily dla ETF z watchlisty, 2026-10-19

Na polecenie operatora wykonano dokladnie 2 wywolania: 3.1 Flash-Lite
i 3.8 Flash dla zarejestrowanego ETF `VWCE.DE` (Vanguard FTSE All-World
UCITS ETF, EUR, instrument_id=2), obecnego na watchliscie. Nie zgadywano
metadanych brakujacych wpisow. Bez retry, fallbacku, zmiany produkcyjnego
modelu i wysylek Telegram. Testowano faze research, nie dostarczenie /daily.

Prompt zostal przechwycony przez produkcyjny ManualInstrumentResearch.generate
z silnikiem offline, bez zapisu briefingu. Poprzedni kontekst z normalnego
BriefingRepository.previous_context: briefing_id=8. Wspolny as_of:
2026-10-19T09:46:01.668706Z. Zachowano obecna logike: yesterday_start
2026-10-18T00:00:00+02:00, today_end 2026-10-20T00:00:00+02:00; nie przesuwano
raportu na ostatnia sesje. Pytanie research ma 3891 znakow. Wspolny wrapper
Gemini i body obu requestow byly identyczne; roznil sie tylko model w URL.
SHA256 body: `923f0c59cb625f43dd9708db89dd3111f854f98b48728a3dfa142b37b6d79b89`.
Przed wyslaniem kazdego zadania hook sprawdzil zgodnosc z zamrozonym body.

| Model | HTTP | Czas s | Input | Odpowiedz | Myslenie | Razem | Search/grounding |
|---|---:|---:|---:|---:|---|---:|---|
| gemini-3.1-flash-lite | 200 | 2.835 | 1318 | 303 | brak pola | 1621 | brak metadanych |
| gemini-3.8-flash | 200 | 31.525 | 2877 | 201 | 3196 | 6274 | brak metadanych |

Oba requesty zawieraly tools.google_search, ale w obu surowych odpowiedziach
brak groundingMetadata/searchEntryPoint. To nie utrata danych przez parser;
brak metadanych nie dowodzi braku wywolania Search ani braku oplaty.
Oba modele wywolalyby obecne ostrzezenie briefingu. Lite zmienil date raportu
na 16.10 i podal konkretne ceny oraz przyblizony wynik PLN bez potwierdzenia
zrodlem. 3.8 zachowal 18.10, nie wyliczyl wyniku, ale dodal niepotwierdzone
twierdzenie o braku wydarzen. Tych twierdzen rynkowych nie weryfikowano
niezaleznie i nie nalezy ich traktowac jako zweryfikowanego briefingu.

W ledgerze zapisano 2 zdarzenia success/HTTP 200, purpose `daily_model_probe`,
run_id `daily-probe-20261019T094601668706Z`. Dzienny licznik 3 -> 5.
Budzet metadane + szacunki 64 -> 70/4000, metadane pozostaly 19,
szacunki 45 -> 51 (2 * 3); pozostalo 3930. Import billingowy nie doliczany.
Fingerprint portfolio/watchlisty bez zmian. Briefings: nadal 14 rekordow,
max id=14; zadnych nowych notatek, digestow ani prob wysylki.

W zestawieniu z potwierdzonym Search na prostym pytaniu NBP dla obu modeli
wynik wskazuje na potrzebe zbadania promptu/kontekstu daily, nie uzasadnia
samej zamiany Lite na 3.8. Jedna para nie izoluje przyczyny. Kandydaci do
osobnego testu: rozbudowane instrukcje, zakaz linkow/zrodel, poprzedni kontekst
i data raportu przypadajaca na niedziele. Nie wykonywano dodatkowych prob.

Prywatne artefakty: `~/.local/state/eclipsis/daily-model-probe/daily-probe-20261019T094601668706Z/`.
Plan zawiera pelny prompt, generation_input, zamrozone body, fingerprint
stanu i poczatkowe liczniki; pliki modeli zawieraja surowe odpowiedzi,
tekst i metadane; summary zawiera dowody zgodnosci body i zapisu do ledgeru.

## Kontrola Search na swiezych danych NBP, 2026-10-19

Na polecenie operatora wykonano dokladnie 3 wywolania: po jednym na
3.1 Flash-Lite, 3.6 Flash i 3.8 Flash. Bez retry, fallbacku, zmian modelu
produkcyjnego, zatrzymywania bota i testowych wiadomosci Telegram.
Ten sam adapter, wspolny prompt i wlaczony Google Search; timeout 90 s.
Konfiguracja zostala przejeta wewnatrz skryptu ze srodowiska dzialajacego
bota, bez wyswietlania sekretow. Zapis przez normalny ledger i dzienny limiter.

Pytanie wymagalo sprawdzenia najnowszej tabeli A NBP dostepnej do
2026-10-19T11:38:19.046141+02:00: numeru, daty, kursow EUR/PLN, USD/PLN
i GBP/PLN do czterech miejsc oraz oficjalnego adresu zrodla. Jezeli dzisiejsza
tabela nie byla dostepna, nalezalo wskazac ostatnia dostepna; zakaz zgadywania
i odpowiedzi z pamieci. Zwykly tekst do 140 slow, bez JSON. Pelny prompt
i requesty sa w prywatnych artefaktach. Bylo to pytanie kontrolne, NIE /daily.

| Model | HTTP | Czas s | Input | Odpowiedz | Myslenie | Razem | Search | Chunks | Supports |
|---|---:|---:|---:|---:|---|---:|---:|---:|---:|
| gemini-3.1-flash-lite | 200 | 3.106 | 328 | 183 | brak pola | 511 | 2 | 4 | 6 |
| gemini-3.6-flash | 200 | 11.875 | 704 | 227 | 1563 | 2494 | 3 | 3 | 6 |
| gemini-3.8-flash | 200 | 19.758 | 832 | 200 | 1569 | 2601 | 2 | 2 | 4 |

Wersje modeli w odpowiedziach zgadzaly sie z zadanymi. Trzy odpowiedzi
spelniaja warunek briefingu: dodatnie queries i chunks. 3.6 dodatkowo
raportowal 235 cached tokens, nie doliczamy ich ponownie do total.
Suma: input 1864, odpowiedz 610, jawne myslenie 3132, total 5606, Search 7.
To jedna proba na model, nie reprezentatywny ranking ani pomiar kosztu PLN.

Wszystkie modele podaly tabele 202/A/NBP/2026 z 16.10.2026 i kursy
EUR 4.3661, USD 3.8827, GBP 5.1746. Numer, data i te trzy kursy zostaly
niezaleznie porownane z oficjalnym archiwum API NBP dla 2026-10-16.
Jakosc linkow jest ograniczona: Lite podal strone glowna NBP, pozostale
modele dynamiczny endpoint najnowszej tabeli zamiast datowanego archiwum.

W ledgerze zapisano 3 zdarzenia success/HTTP 200, purpose `search_model_probe`,
run_id `search-probe-20261019T093819046141Z`. Dzienny licznik wzrosl 0 -> 3.
Wedlug reguly metadane + szacunki: 57 -> 64/4000, metadane 12 -> 19,
szacunki pozostaly 45; pozostalo 3936. Nie doliczano importu billingowego.
Wniosek: Lite potrafi obecnie uruchomic potwierdzony Search. Wynik nie
rozstrzyga przyczyny brakujacego grounding w /daily; wymaga to osobnego
porownania na identycznym promptcie i kontekscie briefingu, bez slepych rerunow.

Prywatne artefakty: `~/.local/state/eclipsis/search-model-probe/search-probe-20261019T093819046141Z/`.
Zawieraja plan, pelne request body bez naglowkow autoryzacji, surowe odpowiedzi,
tekst modeli, metadane, identyfikatory zapisanych zdarzen i podsumowanie.

## Kontrola tekst vs JSON briefingu, 2026-10-17

Na polecenie operatora wykonano dokladnie dwa wywolania tego samego
`gemini-3.1-flash-lite`, 16:03:57-16:04:04 UTC. Wspolny instrument, punkt
odciecia, kontekst wczoraj/dzis i zasady researchu. Wariant tekstowy zachowal
instrukcje researchu obecnego briefingu, ale zamiast wymogu JSON i schematu
prosil o zwykly tekst do 220 slow z datami i zrodlami. Drugi wariant byl
dokladnym aktualnym promptem JSON briefingu. Dlugosc pytan: 1153 / 3675 znakow.
To kontrola roznicy format/schemat, nie literalne powtorzenie historycznego
pytania o Nikkei ani izolacja jednego zdania instrukcji.

Zarejestrowane request body poza `contents` byly identyczne: ten sam endpoint,
model, narzedzie `google_search`, timeout 90 s i adapter dodajacy date/styl.
Bez response_mime_type/generationConfig, retry, fallbacku, historii, raportow
DB i wiadomosci Telegram. Zapisywalismy surowe odpowiedzi HTTP i osobno
metadane adaptera, zeby wykluczyc utrate grounding przez parser.

| Wariant | HTTP | Input | Output | Myslenie | Search queries | Chunks | Supports |
|---|---:|---:|---:|---|---|---|---|
| Zwykly tekst | 200 | 529 | 626 | brak pola | 3 | 12 | 10 |
| JSON briefingu + schemat | 200 | 1337 | 736 | brak pola | brak pola | brak pola | brak pola |

Tekst: surowe `groundingMetadata` zawieralo `webSearchQueries`, chunks,
supports i searchEntryPoint. JSON: surowe `groundingMetadata` nieobecne.
Metadane adaptera zgadzaly sie z surowymi, wiec nie jest to blad parsera.

Wniosek: Search dziala w tym modelu i konfiguracji, a kontrolowany wariant
bez narzuconego JSON zwrocil jego potwierdzenie. Glowny trop to laczny wplyw
instrukcji formatu, schematu i dlugosci promptu. Jedna para w stalej kolejnosci
nie dowodzi przyczyny wewnatrz Google, wylaczenia Search przez kazdy JSON,
ani tego, ze brak metadata oznacza niewykonanie lub zerowy koszt Search.
Nie oceniono niezaleznie poprawnosci faktow zwyklej odpowiedzi.

Razem 1866 input + 1362 output = 3228 tokenow. Ochronne jednostki Search
4 za trzy queries (+20% w gore) oraz 32 zachowane za brak metadanych:
budzet 187 -> 223/4000, pozostalo 3777. Nie jest to ilosc billingowa.
Bot przez caly test aktywny; konfiguracja produkcyjna i runner bez zmian.
Kolejny krok do uzgodnienia: research bez narzuconego JSON, potem osobne
pakowanie wyniku, z zachowaniem walidacji grounding i zrodel.

Surowe requesty/odpowiedzi, skrypt i summary zachowano prywatnie na Pi:
`~/.local/state/eclipsis/search-comparison/20261017T160357Z/`.
Nie sa czescia repozytorium. Nie wysylano danych o wielkosci pozycji.
