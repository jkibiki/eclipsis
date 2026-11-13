# Źródła danych

> **Status:** opis wdrożonych zachowań (sekcja Stooq) oraz przewodnik projektowy z przykładami integracji. Przed użyciem przykładów sprawdź aktualne limity, licencje, dostępność symboli i zasady redystrybucji danych. Nie traktuj danych z nieoficjalnych źródeł jako notowań w czasie rzeczywistym.

## Zasady wyboru i obsługi źródeł

- Wydziel adapter dla każdego dostawcy. Normalizuj dane do wspólnego formatu dopiero po walidacji.
- Zapisuj dostawcę, symbol źródłowy, czas pobrania, czas obserwacji, walutę i ewentualne opóźnienie.
- Używaj timeoutów, ograniczonej liczby ponowień z backoffem oraz cache. Błąd źródła nie powinien kasować ostatniego poprawnego odczytu.
- Rozróżniaj brak danych od wartości `0`; nieaktualne wyceny wyraźnie oznaczaj w odpowiedziach.
- Sprawdź warunki użycia przed utrwalaniem lub prezentowaniem danych innym osobom. Publiczny dostęp do strony nie oznacza prawa do scrapingu ani redystrybucji.
- Przechowuj sekrety poza Git i logami. Klucze API trzymaj w zmiennych środowiskowych lub menedżerze sekretów.

## Ceny i kursy walut

### Daily i weekly backfill ledgera

Zwykły daily refresh używa `tracked_symbols()`: dodatnich ilości otwartych
pozycji ledgera, pozycji starego portfela tylko dla symboli bez historii
ledgera, watchlisty oraz jawnie śledzonych par FX. Zamknięte pozycje ledgera
nie są codziennie odpytwane; ich zapisane notowania pozostają w `price_history`.

Do `/results-ledger` można uzupełnić brakującą historię przez:

```bash
python -m scripts.backfill_prices --weekly-ledger --dry-run
python -m scripts.backfill_prices --weekly-ledger 20
```

Tryb weekly planuje piątkowe granice ostatnich 20 tygodni (lub podaną liczbę),
otwarte aktywa oraz symbole z BUY/SELL w raportowanym oknie, wraz z potrzebnymi
kursami FX. Pomija symbol/tydzień, jeśli `price_history` ma już notowanie z tego
tygodnia. `--dry-run` pokazuje liczbę brakujących slotów bez połączenia z
dostawcą; uruchom go przed backfillem, aby oszacować wolumen i limity API.
Dotychczasowy tryb `--iso-week ... --year ...` nadal uzupełnia dni robocze.
Yahoo używa mapowań suffixów XTB `.FR`→`.PA`, `.UK`→`.L`, `.PL`→`.WA`
i `.US`→ticker bazowy; zapis w `price_history` zachowuje symbol XTB.
`X7PS.DE` korzysta z alternatywnego listingu `X7PS.MI` tego samego funduszu
Invesco STOXX Europe 600 Optimised Banks (EUR); inne niejednoznaczne tickery
pozostają jawnie nieuzupełnione zamiast otrzymywać zgadywane ceny.

### Stooq: ograniczenie opóźnień

Pomiar z Pi 2026-11-02: endpoint `/q/d/l/` dla PKO na `stooq.pl` i `stooq.com`
odpowiedział HTTP 404, nie CSV z notowaniami. Dostępność serwera nie oznacza
dostępności danych. Nie obchodzimy ograniczeń źródła ani nie uznajemy HTML za cenę.
Adapter ma domyślny timeout 3 s. Po błędzie sieciowym router nie ponawia Stooq
i pomija ten provider dla kolejnych symboli przez 60 s; potem próbuje ponownie.
Cooldown jest lokalny dla instancji routera, nie trwały. HTTP 404/unsupported
przechodzi od razu do yfinance, bez blokowania wszystkich symboli. Retry innych
dostawców pozostaje bez zmian. Ostatnie poprawne ceny nie są usuwane.

Symbole legacy `PKO`/`PKOBP`/`PZU` oraz kanoniczne `PKO.WA`/`PZU.WA` są
mapowane jawnie na ticker `PKO`/`PZU` z MIC `XWAR` w Twelve Data, następnie na
listing GPW Yahoo (`PKO.WA`/`PZU.WA`). Ta trasa nie odpytuje Stooq. Wymaga
działającego `TWELVE_DATA_API_KEY` oraz dostępu planu do instrumentu; w razie
odmowy nadal działa fallback Yahoo. Twelve Data
opisuje `/quote` jako bieżącą lub ostatnią dostępną cenę, ale to nie jest feed
wskaźnikowej ceny aukcyjnej przed otwarciem GPW. Aktualizacji przed sesją nie
należy zakładać; sam refresh nie usuwa tej różnicy względem kwotowań brokera.

### yfinance

Biblioteka `yfinance` jest wygodna do prototypowania i pobierania historycznych danych Yahoo Finance. Nie jest oficjalnym API Yahoo, może zmieniać zachowanie, mieć ograniczenia i nie zapewnia SLA. Sprawdź warunki Yahoo Finance, szczególnie przed wykorzystaniem komercyjnym lub udostępnianiem danych.

```python
import yfinance as yf

history = yf.download(
    "VWCE.DE",
    period="5d",
    interval="1d",
    auto_adjust=False,
    progress=False,
)
if history.empty:
    raise RuntimeError("Brak danych dla VWCE.DE")

last = history.iloc[-1]
print({
    "date": str(history.index[-1].date()),
    "close": float(last["Close"].iloc[0] if hasattr(last["Close"], "iloc") else last["Close"]),
})
```

> Przy pojedynczym symbolu kolumny mogą różnić się zależnie od wersji biblioteki. W produkcyjnym adapterze jawnie obsłuż format zwracany przez przypiętą wersję i testuj symbole giełdowe dla faktycznie używanych rynków.

### Alpha Vantage

Alpha Vantage udostępnia ceny i kursy walut przez HTTP. Wymaga klucza; limity i dostępność planów mogą się zmieniać. Bezpłatny limit może być niewystarczający dla wielu instrumentów lub częstego odpytywania.

```python
import os
import requests

response = requests.get(
    "https://www.alphavantage.co/query",
    params={
        "function": "TIME_SERIES_DAILY",
        "symbol": "IBM",
        "apikey": os.environ["ALPHA_VANTAGE_API_KEY"],
    },
    timeout=15,
)
response.raise_for_status()
payload = response.json()
series = payload.get("Time Series (Daily)")
if not series:
    raise RuntimeError(f"Alpha Vantage nie zwrócił szeregu czasowego: {payload}")

date, bar = max(series.items())
print(date, bar["4. close"])
```

### FRED

FRED (Federal Reserve Bank of St. Louis) jest źródłem makroekonomicznych szeregów czasowych, a nie uniwersalnym feedem cen akcji. Wymaga klucza API. Przykład pobiera dzienny kurs USD/EUR z serii `DEXUSEU`; sprawdź metadane i jednostkę serii przed konwersją.

```python
import os
import requests

response = requests.get(
    "https://api.stlouisfed.org/fred/series/observations",
    params={
        "series_id": "DEXUSEU",
        "api_key": os.environ["FRED_API_KEY"],
        "file_type": "json",
        "sort_order": "desc",
        "limit": 5,
    },
    timeout=15,
)
response.raise_for_status()
observations = response.json()["observations"]
latest = next((row for row in observations if row["value"] != "."), None)
if latest is None:
    raise RuntimeError("Brak ostatniej obserwacji FRED")

print(latest["date"], latest["value"])
```

### Kursy FX

Przy bieżącym refreshu `BASE/QUOTE` router najpierw próbuje Twelve Data `/quote`,
a następnie [NBP Web API](https://api.nbp.pl/) table A (`mid`). Pozwala to
korzystać z bieżącego kursu rynkowego przed publikacją dziennej tabeli NBP;
wymaga klucza `TWELVE_DATA_API_KEY` i dostępu planu do danej pary. Dla jawnego
`trading_date` kolejność jest odwrotna: NBP jest źródłem dziennego fixingu,
Twelve Data fallbackiem. `CCY/PLN` używa opublikowanego mid, `PLN/CCY` go
odwraca, a crossy inne niż PLN są triangulowane przez PLN z tej samej tabeli
i daty. NBP nie publikuje bieżącego kursu FX przed porannym fixingiem. Kurs
rynkowy z Twelve Data nie musi być identyczny z kwotowaniem XTB.

## Newsy i RSS

### RSS przez `feedparser`

RSS jest prostym sposobem agregacji nagłówków z wydawców, którzy publikują feed. Zakres, kompletność i warunki wykorzystania zależą od wydawcy. Szanuj `robots.txt` i warunki serwisu; RSS nie zawsze daje prawo do przechowywania pełnej treści.

```python
import feedparser

feed = feedparser.parse("https://www.sec.gov/news/pressreleases.rss")
if feed.bozo:
    print("Ostrzeżenie: feed może być niepoprawny:", feed.bozo_exception)

for item in feed.entries[:10]:
    print({
        "title": item.get("title"),
        "url": item.get("link"),
        "published": item.get("published"),
    })
```

Lista RSS powinna być konfigurowalna (URL, nazwa wydawcy, język, częstotliwość odpytywania). Usuwaj duplikaty po kanonicznym URL lub identyfikatorze wpisu.

### NewsAPI

NewsAPI pozwala wyszukiwać artykuły przez API i wymaga klucza. Plany mogą różnić się pod względem opóźnienia, historii, zastosowań produkcyjnych i prawa do wyświetlania treści. Sprawdź aktualne warunki planu przed zależnością od usługi.

```python
import os
import requests

response = requests.get(
    "https://newsapi.org/v2/everything",
    params={"q": '"Federal Reserve" OR "interest rates"', "language": "en", "pageSize": 10},
    headers={"X-Api-Key": os.environ["NEWS_API_KEY"]},
    timeout=15,
)
response.raise_for_status()
for article in response.json().get("articles", []):
    print(article.get("publishedAt"), article.get("title"), article.get("url"))
```

Przechowuj metadane i linki zgodnie z licencją dostawcy. Nie kopiuj pełnych artykułów do bazy bez odpowiednich praw.

## ETF holdings: CSV i PDF

Najpierw korzystaj z oficjalnych plików holdings udostępnianych przez emitenta funduszu. CSV jest zwykle stabilniejszy do automatyzacji niż PDF; formaty plików, nazwy kolumn i częstotliwość aktualizacji mogą się zmieniać.

Przykład CSV:

```python
import pandas as pd

holdings = pd.read_csv("issuer-holdings.csv")
required = {"Ticker", "Weight"}
if not required.issubset(holdings.columns):
    raise ValueError(f"Nieoczekiwane kolumny holdings: {list(holdings.columns)}")

holdings = holdings.rename(columns={"Ticker": "symbol", "Weight": "weight"})
holdings["weight"] = pd.to_numeric(holdings["weight"], errors="coerce")
holdings = holdings.dropna(subset=["symbol", "weight"])
print(holdings[["symbol", "weight"]].head())
```

Gdy emitent publikuje wyłącznie PDF, można przetestować `pdfplumber` (tekst/tabele) lub `camelot` (tabele; zależności systemowe zależą od trybu). Zawsze sprawdź wynik względem sumy wag, liczby pozycji i próbki ręcznej — ekstrakcja PDF może po cichu pomylić kolumny.

```python
import pdfplumber

with pdfplumber.open("issuer-holdings.pdf") as pdf:
    for page in pdf.pages:
        for table in page.extract_tables():
            for row in table[:5]:
                print(row)
```

Zapisuj datę snapshotu, URL źródła, walutę, metodę parsowania i status walidacji. Holdings są często opóźnione i nie zawsze odzwierciedlają bieżący skład.

## Kalendarz wydarzeń

### SEC EDGAR

SEC udostępnia zgłoszenia spółek i dane EDGAR. To nie jest kompletny kalendarz wszystkich wydarzeń rynkowych. Przy automatycznych żądaniach ustaw identyfikujący `User-Agent`, respektuj politykę fair access i limity SEC oraz stosuj cache.

```python
import os
import requests

headers = {
    "User-Agent": os.environ["SEC_USER_AGENT"],  # np. aplikacja i kontakt techniczny
    "Accept-Encoding": "gzip, deflate",
}
response = requests.get(
    "https://data.sec.gov/submissions/CIK0000320193.json",
    headers=headers,
    timeout=15,
)
response.raise_for_status()
recent = response.json()["filings"]["recent"]
for form, filed, accession in zip(
    recent["form"], recent["filingDate"], recent["accessionNumber"]
):
    if form in {"10-K", "10-Q", "8-K"}:
        print(form, filed, accession)
```

Przykładowy CIK powyżej należy do Apple. Dla innej spółki użyj jej CIK z SEC i zachowaj zera wiodące. Zgłoszenia nie są potwierdzeniem wydarzenia z wyprzedzeniem; dla zdarzeń spółek sprawdź też komunikaty emitenta.

### Investing.com

Nie zakładaj stabilnego, oficjalnego API kalendarza Investing.com. Scraping stron może być niedozwolony, blokowany lub łamać się po zmianach HTML. Najpierw sprawdź warunki serwisu i wybierz licencjonowanego dostawcę z API/eksportem. W Eclipsis traktuj Investing.com jako ręczne źródło do weryfikacji, dopóki nie zostaną potwierdzone warunki integracji.

Przykład bezpiecznego kierunku: adapter kalendarza przyjmuje dane z zatwierdzonego API i normalizuje je do wspólnego modelu:

```python
def normalize_event(raw: dict) -> dict:
    required = ("title", "scheduled_at", "timezone", "source")
    missing = [key for key in required if not raw.get(key)]
    if missing:
        raise ValueError(f"Brak pól wydarzenia: {missing}")
    return {
        "title": raw["title"],
        "scheduled_at": raw["scheduled_at"],
        "timezone": raw["timezone"],
        "country": raw.get("country"),
        "importance": raw.get("importance"),
        "source": raw["source"],
    }
```

## Sentiment i dodatkowe dane rynkowe

Sentiment z nagłówków lub wpisów społecznościowych jest sygnałem szumowym, zależnym od języka, źródła i modelu. Nie zastępuje wyceny ani danych fundamentalnych. Przechowuj osobno wynik modelu, nazwę/wersję modelu, tekst wejściowy lub jego dozwolony skrót oraz czas analizy; nie przedstawiaj wyniku jako faktu.

Prosty schemat wyniku:

```python
sentiment_record = {
    "source_id": "article:example-123",
    "label": "neutral",       # positive / neutral / negative
    "score": 0.12,            # zakres i znaczenie określa konkretny model
    "model": "configured-model-name",
    "analyzed_at": "2026-10-01T12:00:00Z",
}
```

Dodatkowe metryki (np. wolumen, rentowności, indeksy, dywidendy i splity) dobieraj osobno dla każdego rynku. Dane makro FRED i SEC mają inne częstotliwości oraz znaczenie niż notowania. Zachowaj jednostki, walutę, strefę czasową i definicję każdego pola, a obliczenia portfela wykonuj deterministycznie poza LLM.

## Proponowany stack techniczny

- **HTTP:** `requests` lub `httpx`, jawne timeouty, walidacja statusu i ograniczone retry.
- **RSS:** `feedparser`.
- **CSV/PDF:** `pandas`, `pdfplumber`; dodatkowe narzędzia dopiero po sprawdzeniu wymagań systemowych.
- **Konfiguracja:** zmienne środowiskowe, walidowane na starcie; sekrety poza repozytorium.
- **Normalizacja i trwałość:** adaptery źródeł → modele domenowe → PostgreSQL; UTC dla czasu zapisu, jawna strefa źródła dla eventów.
- **Scheduler/cache:** prosty scheduler i PostgreSQL na start; zewnętrzna kolejka/cache dopiero, gdy skala tego wymaga.
- **Jakość:** testy adapterów na zapisanych, zanonimizowanych fixture’ach; nie polegaj w testach jednostkowych na żywych API.

Nie instaluj wszystkich wymienionych bibliotek „na zapas”. Wybierz źródło dla konkretnego zakresu MVP, sprawdź licencję i dodaj tylko potrzebny adapter.

## Koszty i ograniczenia

| Źródło | Koszt/licencja | Uwagi |
|---|---|---|
| yfinance/Yahoo Finance | Brak gwarancji SLA; warunki Yahoo mają zastosowanie | Nieoficjalny interfejs; limity, opóźnienia i dostępność mogą się zmienić |
| Alpha Vantage | Plany i limity zależą od aktualnej oferty | Klucz API; bezpłatny plan może ograniczać częstotliwość |
| FRED | API zwykle dostępne bez opłat, wymaga klucza | Dane makro, nie pełny feed cen; sprawdź warunki konkretnych serii |
| RSS wydawców | Zwykle bez opłaty za samo pobranie feedu | Prawa do treści i przechowywania określa wydawca |
| NewsAPI | Plany z różnymi limitami i zastosowaniami | Sprawdź dostęp produkcyjny, opóźnienie i prawa do wyświetlania |
| Holdings emitentów | Zależy od emitenta i warunków użycia | Często darmowe, ale format i częstotliwość aktualizacji różne |
| SEC EDGAR | Dane publiczne; obowiązuje polityka dostępu SEC | Ustaw `User-Agent`, cache i ogranicz częstotliwość |
| Kalendarz Investing.com | Zależny od warunków serwisu | Nie zakładaj prawa do scrapingu ani darmowego API |

Koszty planów zmieniają się. Przed wdrożeniem sprawdź cennik i licencję u dostawcy; uwzględnij też czas utrzymania adapterów, transfer, przechowywanie i backup.

## Troubleshooting

| Objaw | Możliwa przyczyna / działanie |
|---|---|
| API zwraca pusty wynik | Sprawdź symbol/CIK, parametry, okres, walutę i dostępność serii; nie zapisuj pustego wyniku jako zera |
| Odpowiedź zawiera komunikat o limicie | Zmniejsz częstotliwość, dodaj cache/backoff albo użyj odpowiedniego planu |
| Cena wygląda na nieaktualną | Porównaj czas obserwacji i pobrania; sprawdź opóźnienie rynku, święta i strefę czasową |
| Błąd autoryzacji | Zweryfikuj nazwę zmiennej i zakres/ważność klucza; nie wypisuj wartości sekretu |
| Zmienił się format CSV/PDF | Zatrzymaj import, zachowaj poprzedni snapshot i popraw mapowanie po walidacji |
| Duplikaty newsów | Ujednolić URL, usunąć parametry śledzące i stosować unikalny klucz wpisu |
| Brak danych z Investing.com | Nie obchodź blokad; sprawdź warunki i zastosuj autoryzowane źródło alternatywne |

## Źródła

- [yfinance — dokumentacja](https://ranaroussi.github.io/yfinance/)
- [Alpha Vantage — dokumentacja API](https://www.alphavantage.co/documentation/)
- [FRED — API](https://fred.stlouisfed.org/docs/api/fred/)
- [NBP — Web API](https://api.nbp.pl/)
- [feedparser — dokumentacja](https://feedparser.readthedocs.io/)
- [NewsAPI — dokumentacja](https://newsapi.org/docs)
- [SEC EDGAR — API i dane](https://www.sec.gov/edgar/sec-api-documentation)
- [SEC — polityka fair access](https://www.sec.gov/os/accessing-edgar-data)
- [pdfplumber — dokumentacja](https://github.com/jsvine/pdfplumber)
- [Camelot — dokumentacja](https://camelot-py.readthedocs.io/)
