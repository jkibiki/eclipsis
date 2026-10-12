# Chromium + Selenium na Raspberry Pi (GUI)

**Status: plan setupu, automatyzacja nie została sprawdzona na Pi.**
Użytkownik deklaruje działające GUI/przeglądarkę. Eksperyment używa Gemini
Free w przeglądarce, nie API. Zapisuj dowody w [MVP_STATUS.md](MVP_STATUS.md).

## 1. Sprawdź sesję i wersje

W terminalu uruchomionym w sesji graficznej Pi:

```bash
command -v chromium || command -v chromium-browser
command -v chromedriver
chromium --version
chromedriver --version
printf 'DISPLAY=%s\nWAYLAND_DISPLAY=%s\n' "$DISPLAY" "$WAYLAND_DISPLAY"
```

Jeśli system używa nazwy `chromium-browser`, zastąp nią `chromium` w testach.
Przed instalacją sprawdź pakiety dla swojej wersji Raspberry Pi OS:

```bash
apt-cache policy chromium chromium-driver
sudo apt update
sudo apt install chromium chromium-driver
```

Nazwy pakietów zależą od systemu. Preferuj Chromium i driver z tego samego
repozytorium systemowego i zgodną główną wersję; nie pobieraj przypadkowego
ChromeDriver dla x86 na ARM. Uruchamiaj jako zwykły użytkownik, nie root.

## 2. Python i test bez konta

W aktywnym środowisku Python projektu zainstaluj Selenium:

```bash
python -m pip install -r requirements.txt
python -m pip show selenium
```

To ręczny test infrastruktury. Selenium jest przypięte w `requirements.txt`;
adaptery i konfigurację opisuje [LLM_ARCHITECTURE.md](LLM_ARCHITECTURE.md).
Nie potrzeba nowej biblioteki Telegram; bot już używa `httpx`.

W tym samym terminalu GUI sprawdź sterownik i inspekcję elementu:

```bash
python - <<'PY'
from selenium import webdriver
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.common.by import By

options = webdriver.ChromeOptions()
options.binary_location = "/usr/bin/chromium"  # dopasuj do command -v
driver = webdriver.Chrome(
    service=Service("/usr/bin/chromedriver"), options=options
)
try:
    driver.set_page_load_timeout(30)
    driver.get("data:text/html,<title>Eclipsis test</title><p id='ready'>OK</p>")
    assert driver.title == "Eclipsis test"
    assert driver.find_element(By.ID, "ready").text == "OK"
    print("Chromium + Selenium GUI: OK")
finally:
    driver.quit()
PY
```

Test otwiera okno, nie wymaga sieci ani logowania. GUI jest wyborem MVP;
headless można ocenić później. Nie dodawaj domyślnie `--no-sandbox`.

## 3. Profil i Gemini Free

Przed automatyzacją sprawdź aktualne warunki korzystania z Gemini/Google,
dostępność funkcji w koncie i politykę danych. Jeśli automatyzacja jest
niedozwolona lub blokowana, zatrzymaj test i zapisz bloker.

Zamknij inne instancje używające tego profilu, a następnie:

```bash
mkdir -p "$HOME/.local/share/eclipsis-gemini"
chmod 700 "$HOME/.local/share/eclipsis-gemini"
chromium --user-data-dir="$HOME/.local/share/eclipsis-gemini" \
  https://gemini.google.com
```

Zaloguj się ręcznie w GUI; nie przekazuj hasła do Selenium. Profil zawiera
sesję konta: trzymaj go poza repozytorium, nie kopiuj cookies do Git,
logów, CI ani nieszyfrowanych backupów. Nie używaj codziennego profilu
Chromium ani jednego profilu jednocześnie w dwóch procesach.

Zadaj ręcznie pytanie o PKO BP, z prośbą o aktualne źródła i daty.
Sprawdź, czy Gemini faktycznie przywołuje źródła; sam tekst modelu nie jest
dowodem wyszukiwania ani prawdziwości danych. Brak źródeł lub odmowę trzeba
pokazać w odpowiedzi, nie ukrywać lokalnym streszczeniem.

## 4. Przygotowanie implementacji Selenium

- Sterownik usługi użyje tej samej ścieżki w `--user-data-dir`.
- Zbadaj DOM aktualnej strony narzędziami Chromium. Selektory pola promptu,
  przycisku wysyłki, odpowiedzi i stanu generacji zależą od wersji UI/języka;
  nie zakładaj, że przykładowe `textarea`/`response-container` istnieją.
- Stosuj `WebDriverWait` i rozpoznanie zakończenia generacji, nie stały
  `sleep(10)`. Zapamiętaj poprzednie odpowiedzi przed wysłaniem i odbieraj
  wyłącznie nową, niepustą odpowiedź. Testuj dwa kolejne pytania.
- Brak loginu, CAPTCHA, limit dostawcy i zmiana DOM to jawne błędy.
  Nie obchodź zabezpieczeń, nie spoofuj user-agenta, nie automatyzuj CAPTCHA.
- Jeden sterownik na serializowaną kolejkę; timeouty, cleanup i kontrola
  długości. Nie wykonuj komend ze strony ani odpowiedzi modelu.

## Diagnostyka

- Nie ma okna: uruchom test w sesji GUI odpowiedniego użytkownika;
  usługa systemd/Compose nie dziedziczy automatycznie DISPLAY/Wayland.
- `SessionNotCreated`: sprawdź binaria, zgodność wersji, uprawnienia
  i blokadę profilu. Nie wyłączaj sandboxa jako szybkiego obejścia.
- Timeout Gemini: sprawdź ręcznie login, sieć, limit i DOM. Zatrzymaj retry,
  gdy nie wiadomo, czy pytanie zostało wysłane.
- Zapisz OS, wersje Chromium/ChromeDriver/Selenium, wynik testu GUI i
  wynik ręcznego Gemini (bez cookies, danych konta, zrzutów prywatnej strony).
