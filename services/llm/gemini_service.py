"""Browser adapters with bounded waits and a fresh conversation per request."""

import os
import math
import shutil
import threading
import time
from urllib.parse import urlsplit

from selenium import webdriver
from selenium.common.exceptions import TimeoutException, WebDriverException
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support.ui import WebDriverWait

from services.logging_config import get_logger
from .base import ServiceError, WebSearchEngine


logger = get_logger("web_search")


class GeminiWebSearchEngine(WebSearchEngine):
    engine = "gemini"
    url = "https://gemini.google.com/app"
    input_selector = "rich-textarea [contenteditable='true'], textarea"
    response_selector = "model-response .markdown"
    busy_selector = "button[aria-label*='Stop'], button[aria-label*='Zatrzymaj']"
    auth_selector = "a[href*='accounts.google.com/ServiceLogin']"

    def __init__(self, headless=None, timeout=None, profile=None, driver_factory=None):
        prefix = self.engine.upper()
        self.headless = (os.getenv(f"{prefix}_HEADLESS", "true").lower() == "true"
                         if headless is None else headless)
        self.timeout = float(timeout if timeout is not None else
                             os.getenv(f"{prefix}_TIMEOUT", "30"))
        if not math.isfinite(self.timeout) or self.timeout <= 0:
            raise ValueError(f"{prefix}_TIMEOUT must be positive")
        self.profile = profile or os.getenv(f"{prefix}_PROFILE_DIR")
        self.driver_factory = driver_factory or self._create_driver
        self._lock = threading.Lock()

    def _create_driver(self):
        options = Options()
        binary = os.getenv("CHROMIUM_BINARY") or shutil.which("chromium") or shutil.which(
            "chromium-browser"
        )
        if binary:
            options.binary_location = binary
        if self.headless:
            options.add_argument("--headless=new")
        if self.profile:
            options.add_argument(f"--user-data-dir={os.path.abspath(self.profile)}")
        path = os.getenv("CHROMEDRIVER_PATH") or shutil.which("chromedriver")
        return webdriver.Chrome(options=options, service=Service(path) if path else Service())

    def ask(self, question: str) -> str:
        if not question.strip():
            raise ValueError("Question must not be empty")
        started = time.monotonic()
        context = {"engine": self.engine, "question": question}
        logger.info("Search request", extra={"action": "request", "context": context})
        driver = None
        try:
            with self._lock:
                try:
                    driver = self.driver_factory()
                    driver.set_page_load_timeout(self.timeout)
                    driver.get(self.url)
                    deadline = time.monotonic() + self.timeout

                    def editor_ready(browser):
                        if (urlsplit(browser.current_url).hostname == "accounts.google.com" or any(
                            item.is_displayed() for item in
                            browser.find_elements(By.CSS_SELECTOR, self.auth_selector)
                        )):
                            raise ServiceError("Browser login required", "auth")
                        return next((item for item in browser.find_elements(
                            By.CSS_SELECTOR, self.input_selector
                        ) if item.is_displayed() and item.is_enabled()), False)

                    editor = WebDriverWait(driver, self.timeout).until(editor_ready)
                    previous = len(driver.find_elements(By.CSS_SELECTOR, self.response_selector))
                    editor.click()
                    editor.send_keys(question)
                    editor.send_keys(Keys.ENTER)
                    last_text, stable_since = "", time.monotonic()

                    def completed(browser):
                        nonlocal last_text, stable_since
                        responses = browser.find_elements(By.CSS_SELECTOR, self.response_selector)
                        text = responses[-1].text.strip() if len(responses) > previous else ""
                        busy = any(item.is_displayed() for item in browser.find_elements(
                            By.CSS_SELECTOR, self.busy_selector
                        ))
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
                finally:
                    if driver is not None:
                        try:
                            driver.quit()
                        except WebDriverException:
                            logger.warning("Browser cleanup failed", extra={
                                "action": "cleanup", "context": {"engine": self.engine},
                            })
        except (TimeoutException, WebDriverException, ServiceError) as exc:
            if isinstance(exc, ServiceError):
                error = exc
            elif isinstance(exc, TimeoutException):
                error = ServiceError("Browser search timed out", "timeout")
            else:
                error = ServiceError("Browser/Chromium unavailable or network failure", "connection")
            logger.error(str(error), extra={
                "action": "error", "latency_ms": (time.monotonic() - started) * 1000,
                "context": {**context, "error_kind": error.kind},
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
