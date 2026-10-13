"""Browser adapters with bounded waits and a fresh conversation per request."""

import os
import math
import shutil
import threading
import time
from urllib.parse import urlsplit

from selenium import webdriver
from selenium.common.exceptions import (
    StaleElementReferenceException, TimeoutException, WebDriverException,
)
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support.ui import WebDriverWait

from services.logging_config import get_logger
from .base import (
    AuthenticationError, InvalidInputError, ServiceConnectionError, ServiceError,
    ServiceTimeoutError, WebSearchEngine,
)


logger = get_logger("web_search")


class GeminiWebSearchEngine(WebSearchEngine):
    engine = "gemini"
    browser_based = True
    url = "https://gemini.google.com/app"
    input_selector = "rich-textarea [contenteditable='true'], textarea"
    response_selector = "model-response .markdown"
    busy_selector = "button[aria-label*='Stop'], button[aria-label*='Zatrzymaj']"
    auth_selector = "a[href*='accounts.google.com/ServiceLogin'], button, [role='button']"
    # Consent screens, "try Gemini Advanced" banners and other overlays.
    popup_selector = "[role='dialog'], [role='alertdialog'], .cdk-overlay-pane"

    def __init__(self, headless=None, timeout=None, profile=None, driver_factory=None):
        prefix = self.engine.upper()
        self.headless = (os.getenv(f"{prefix}_HEADLESS", "true").lower() == "true"
                         if headless is None else headless)
        default_timeout = "90" if self.engine == "gemini" else "30"
        self.timeout = float(timeout if timeout is not None else
                             os.getenv(f"{prefix}_TIMEOUT", default_timeout))
        if not math.isfinite(self.timeout) or self.timeout <= 0:
            raise ValueError(f"{prefix}_TIMEOUT must be positive")
        self.profile = profile or os.getenv(f"{prefix}_PROFILE_DIR")
        self.driver_factory = driver_factory or self._create_driver
        self._lock = threading.Lock()

    def _create_driver(self):
        options = Options()
        binary, path = self._browser_paths()
        if binary:
            options.binary_location = binary
        if self.headless:
            options.add_argument("--headless=new")
        if self.profile:
            options.add_argument(f"--user-data-dir={os.path.abspath(self.profile)}")
        return webdriver.Chrome(options=options, service=Service(path) if path else Service())

    def _browser_paths(self):
        binary = os.getenv("CHROMIUM_BINARY") or shutil.which("chromium") or shutil.which(
            "chromium-browser"
        )
        return binary, os.getenv("CHROMEDRIVER_PATH") or shutil.which("chromedriver")

    def health_check(self) -> dict:
        binary, driver = self._browser_paths()
        chromium = bool(binary and os.path.exists(binary))
        return {
            "status": "ok" if chromium else "error", "engine": self.engine,
            "chromium": chromium, "chromedriver": bool(driver and os.path.exists(driver)),
        }

    def _login_required(self, driver):
        if urlsplit(driver.current_url).hostname == "accounts.google.com":
            return True
        for item in driver.find_elements(By.CSS_SELECTOR, self.auth_selector):
            if not item.is_displayed():
                continue
            label = f"{item.text or ''} {item.get_attribute('aria-label') or ''}".casefold()
            if any(marker in label for marker in ("sign in", "log in", "zaloguj")):
                return True
        return False

    def _diagnose(self, driver, stage):
        """Best-effort page state explaining why a wait timed out."""
        info = {"stage": stage}
        try:
            info["host"] = urlsplit(driver.current_url).hostname
            info["auth_required"] = self._login_required(driver)
            info["popups"] = sum(1 for item in driver.find_elements(
                By.CSS_SELECTOR, self.popup_selector) if item.is_displayed())
            info["editor_visible"] = any(item.is_displayed() for item in driver.find_elements(
                By.CSS_SELECTOR, self.input_selector))
            info["responses"] = len(driver.find_elements(By.CSS_SELECTOR, self.response_selector))
        except (WebDriverException, OSError):
            info["diagnostics"] = "unavailable"
        return info

    def _timeout_cause(self, info):
        if info.get("auth_required"):
            return "Gemini wymaga zalogowania w używanym profilu Chromium"
        if info.get("popups"):
            return f"Wykryto popup/okno dialogowe ({info['popups']}) blokujące stronę"
        if info.get("stage") == "page_load":
            return "Strona nie załadowała się w czasie (sieć lub przeciążony Pi)"
        if info.get("editor_visible") is False:
            return "Pole pytania niewidoczne — możliwy popup, baner lub zmiana układu strony"
        return f"Brak kompletnej odpowiedzi w {self.timeout:g}s (możliwy popup lub wolna odpowiedź)"

    def ask(self, question: str) -> str:
        if not question.strip():
            raise InvalidInputError("Question must not be empty",
                                    component=type(self).__name__, cause="Puste pytanie")
        started = time.monotonic()
        context = {"engine": self.engine, "question": question}
        logger.info("Search request", extra={"action": "request", "context": context})
        driver = None
        diagnostics = {}
        stage = "start"
        try:
            with self._lock:
                try:
                    stage = "browser_start"
                    driver = self.driver_factory()
                    driver.set_page_load_timeout(self.timeout)
                    stage = "page_load"
                    driver.get(self.url)
                    stage = "editor"
                    deadline = time.monotonic() + self.timeout

                    def editor_ready(browser):
                        if self._login_required(browser):
                            raise AuthenticationError(
                                "Browser login required", component=type(self).__name__,
                                cause="Strona logowania Google — wygasłe cookies w profilu?",
                            )
                        return next((item for item in browser.find_elements(
                            By.CSS_SELECTOR, self.input_selector
                        ) if item.is_displayed() and item.is_enabled()), False)

                    editor = WebDriverWait(driver, self.timeout).until(editor_ready)
                    previous = len(driver.find_elements(By.CSS_SELECTOR, self.response_selector))
                    editor.send_keys(question)
                    editor.send_keys(Keys.ENTER)
                    stage = "answer"
                    last_text, stable_since = "", time.monotonic()

                    def completed(browser):
                        nonlocal last_text, stable_since
                        if self._login_required(browser):
                            raise AuthenticationError(
                                "Browser login required", component=type(self).__name__,
                                cause="Strona logowania Google — wygasłe cookies w profilu?",
                            )
                        try:
                            responses = browser.find_elements(
                                By.CSS_SELECTOR, self.response_selector
                            )
                            text = responses[-1].text.strip() if len(responses) > previous else ""
                            busy = any(item.is_displayed() for item in browser.find_elements(
                                By.CSS_SELECTOR, self.busy_selector
                            ))
                        except StaleElementReferenceException:
                            last_text, stable_since = "", time.monotonic()
                            return False
                        if text != last_text or busy:
                            last_text, stable_since = text, time.monotonic()
                            return False
                        return text if text and time.monotonic() - stable_since >= 2 else False

                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutException()
                    answer = WebDriverWait(driver, remaining).until(completed)
                    response = driver.find_elements(By.CSS_SELECTOR, self.response_selector)[-1]
                    links = []
                    for link in response.find_elements(By.CSS_SELECTOR, "a[href]"):
                        href = link.get_attribute("href") or ""
                        if href.startswith(("https://", "http://")) and href not in links:
                            links.append(href)
                    if links:
                        answer += "\n\nŹródła/linki:\n" + "\n".join(links)
                except TimeoutException:
                    if driver is not None:
                        diagnostics = self._diagnose(driver, stage)
                    raise
                finally:
                    if driver is not None:
                        try:
                            driver.quit()
                        except WebDriverException:
                            logger.warning("Browser cleanup failed", extra={
                                "action": "cleanup", "context": {"engine": self.engine},
                            })
        except (TimeoutException, WebDriverException, ServiceError, OSError) as exc:
            component = type(self).__name__
            if isinstance(exc, ServiceError):
                error = exc
            elif isinstance(exc, TimeoutException):
                diagnostics = diagnostics or {"stage": stage}
                error = ServiceTimeoutError(
                    f"Browser search timed out after {self.timeout:g}s (stage: {stage})",
                    component=component, cause=self._timeout_cause(diagnostics),
                )
            else:
                error = ServiceConnectionError(
                    "Browser/Chromium unavailable or network failure", component=component,
                    cause=("Nie udało się uruchomić Chromium/chromedriver"
                           if stage == "browser_start" else
                           "Utracono połączenie z przeglądarką lub siecią"),
                )
            logger.error(str(error), extra={
                "action": "error", "latency_ms": (time.monotonic() - started) * 1000,
                "component": component, "error_type": type(error).__name__,
                "question": question, "cause": error.cause,
                "context": {**context, "error_kind": error.kind, "stage": stage,
                            "diagnostics": diagnostics},
            })
            if error is exc:
                raise
            raise error from exc
        logger.info("Search response", extra={
            "action": "response", "latency_ms": (time.monotonic() - started) * 1000,
            "context": {**context, "response": answer},
        })
        return answer


class CopilotWebSearchEngine(GeminiWebSearchEngine):
    """Consumer Microsoft Copilot, not the Microsoft 365/Office application."""

    engine = "copilot"
    url = "https://copilot.microsoft.com/"
    input_selector = "textarea, [contenteditable='true'][role='textbox']"
    response_selector = "[data-content='ai-message']"
    auth_selector = "a[href*='login.live.com']"
