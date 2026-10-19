"""Untrusted intent extraction and deterministic, read-only plan preparation."""

import json
import re
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from schemas import Currency, Price, Quantity, SYMBOL_PATTERN
from services.llm.base import LocalLLMService, ServiceError
from services.logging_config import get_logger

MIN_CONFIDENCE = 0.85
MAX_INPUT_LENGTH = 1000


class Clarification(ValueError):
    pass


class UnknownInstrument(Clarification):
    def __init__(self, query: str):
        self.query = query
        super().__init__(
            f"Nie znaleziono „{query}” w katalogu instrumentów. "
            "Nie zgaduję tickera bez weryfikacji."
        )


class Action(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    type: Literal[
        "watchlist_add", "watchlist_remove", "portfolio_add", "portfolio_remove"
    ]
    instrument_query: str = Field(min_length=1, max_length=255)
    symbol: str | None = Field(default=None, max_length=20, pattern=SYMBOL_PATTERN)
    quantity: Quantity | None = None
    avg_price: Price | None = None
    currency: Currency | None = None

    @model_validator(mode="after")
    def check_fields(self):
        if not self.instrument_query.strip():
            raise ValueError("instrument_query cannot be blank")
        if self.type != "portfolio_add" and any(
            value is not None for value in (self.quantity, self.avg_price, self.currency)
        ):
            raise ValueError("financial fields only apply to portfolio_add")
        return self


class ActionPlan(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    confidence: float = Field(ge=0, le=1, allow_inf_nan=False)
    actions: tuple[Action, ...] = Field(min_length=1, max_length=4)
    missing_fields: tuple[str, ...] = Field(max_length=12)
    needs_confirmation: Literal[True]


class InstrumentSuggestion(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    confidence: float = Field(ge=0, le=1, allow_inf_nan=False)
    symbol: str = Field(min_length=1, max_length=20, pattern=SYMBOL_PATTERN)
    name: str = Field(min_length=1, max_length=255)
    asset_type: Literal["STOCK", "ETF"]
    currency: Currency
    exchange: str = Field(min_length=1, max_length=100)


PROMPT = (
    "Polish command -> JSON only, no Markdown. Do not execute.\n"
    "Types: watchlist_add, watchlist_remove, portfolio_add (new holding, not a trade), "
    "portfolio_remove (entire holding).\n"
    "Preserve instrument_query. Omit symbol; Python resolves it. Confidence is clarity "
    "of intent, not ticker knowledge; unsupported intent => 0.\n"
    "Every action requires type and instrument_query. "
    "Only portfolio_add has quantity, avg_price, currency. Copy supplied values; never invent them. "
    "Missing values=null; list paths like actions[0].quantity in missing_fields "
    "using the correct index.\n"
    'usun z watchlisty BSP -> {"confidence":1.0,"actions":[{"type":"watchlist_remove",'
    '"instrument_query":"BSP"}],"missing_fields":[],"needs_confirmation":true}\n'
    'dodaj PZU do portfela 144 akcje po 51.70 PLN -> '
    'Output: {"confidence":1.0,"actions":[{"type":"portfolio_add","instrument_query":"PZU",'
    '"quantity":144,"avg_price":51.70,"currency":"PLN"}],'
    '"missing_fields":[],"needs_confirmation":true}'
)

_QUERY = r"(?P<query>[\w .&/-]{1,255}?)"
_WATCH = r"(?:watcha|watch|watchlisty|watchlistę|watchliste)"
_PORTFOLIO = r"(?:portfela|portfolio)"
_SHARES = r"(?:akcji|akcje|akcja|sztuk|sztuki|szt\.)"
_NUMBER = r"\d+(?:[,.]\d+)?"
_DETAILS = (
    rf"(?P<quantity>{_NUMBER}) {_SHARES} "
    rf"{_QUERY} po (?P<price>{_NUMBER})(?: (?P<currency>PLN|EUR|USD|GBP|zł))?"
)
_TAIL = (
    rf"(?P<quantity>{_NUMBER}) {_SHARES} "
    rf"po (?P<price>{_NUMBER})(?: (?P<currency>PLN|EUR|USD|GBP|zł))?"
)


def _portfolio_action(match: re.Match) -> Action:
    currency = match["currency"]
    return Action(
        type="portfolio_add", instrument_query=match["query"],
        quantity=Decimal(match["quantity"].replace(",", ".")) if match["quantity"] else None,
        avg_price=Decimal(match["price"].replace(",", ".")) if match["price"] else None,
        currency=("PLN" if currency.lower() == "zł" else currency.upper())
        if currency else None,
    )


def _plan(*actions: Action) -> ActionPlan:
    missing = tuple(
        f"actions[{i}].{field}"
        for i, action in enumerate(actions) if action.type == "portfolio_add"
        for field in ("quantity", "avg_price", "currency")
        if getattr(action, field) is None
    )
    return ActionPlan(
        confidence=1.0, actions=actions, missing_fields=missing, needs_confirmation=True,
    )


def deterministic_plan(text: str) -> ActionPlan | None:
    text = " ".join(text.strip().split())
    match = re.fullmatch(
        rf"(?:zdejmij|usuń|usun) {_QUERY} z {_WATCH} i dodaj do {_PORTFOLIO}(?: {_TAIL})?",
        text, re.IGNORECASE,
    )
    if match:
        query = match["query"]
        return _plan(
            Action(type="watchlist_remove", instrument_query=query),
            _portfolio_action(match),
        )
    match = re.fullmatch(
        rf"(?:kupiłem|kupilem) {_DETAILS}", text, re.IGNORECASE,
    )
    if match is None:
        match = re.fullmatch(
            rf"dodaj (?:mi )?{_DETAILS} do {_PORTFOLIO}", text, re.IGNORECASE,
        )
    if match:
        return _plan(_portfolio_action(match))
    match = re.fullmatch(
        rf"dodaj (?:mi )?{_QUERY} do {_PORTFOLIO}(?: {_TAIL})?", text, re.IGNORECASE,
    )
    if match:
        return _plan(_portfolio_action(match))
    for pattern, action_type in (
        (rf"dodaj (?:mi )?{_QUERY} do {_WATCH}", "watchlist_add"),
        (rf"(?:zdejmij|usuń|usun) {_QUERY} z {_WATCH}", "watchlist_remove"),
        (rf"(?:zdejmij|usuń|usun) z {_WATCH} {_QUERY}", "watchlist_remove"),
        (rf"(?:usuń|usun) {_QUERY} z {_PORTFOLIO}", "portfolio_remove"),
    ):
        match = re.fullmatch(pattern, text, re.IGNORECASE)
        if match:
            return _plan(Action(type=action_type, instrument_query=match["query"]))
    return None


def is_action_request(text: str) -> bool:
    try:
        return deterministic_plan(text) is not None
    except ValueError:
        return True


class IntentParser:
    def __init__(self, llm: LocalLLMService | None = None, *, fallback: LocalLLMService | None = None):
        self.llm = llm
        self.fallback = fallback

    def parse(self, text: str) -> ActionPlan:
        if not 0 < len(text) <= MAX_INPUT_LENGTH or text.lstrip().startswith("/"):
            raise Clarification("Podaj krótkie polecenie (maks. 1000 znaków).")
        plan = deterministic_plan(text)
        if plan is not None:
            return plan
        if self.llm is None:
            raise Clarification(
                "Doprecyzuj polecenie, np. „dodaj PKO do watcha” lub "
                "„kupiłem 5 akcji PKO po 51,20 PLN”. Pytania kieruj przez /ask."
            )
        try:
            return self._model_plan(self.llm, text)
        except (ServiceError, ValueError) as error:
            if self.fallback is None:
                raise
            get_logger("llm").warning("Local intent failed; trying cloud interpreter", extra={
                "action": "fallback", "context": {"error_type": type(error).__name__},
            })
            return self._model_plan(self.fallback, text)

    @staticmethod
    def _model_plan(model, text):
        raw = model.format_response(text, PROMPT)
        from_model = getattr(
            model, "last_response_from_model",
            getattr(model, "last_error", None) is None,
        )
        if not from_model:
            if isinstance(getattr(model, "last_error", None), ServiceError):
                raise model.last_error
            raise ServiceError("Intent model failed", "response", component="IntentParser")
        if not isinstance(raw, str) or len(raw) > 16000:
            raise Clarification("Nieprawidłowy plan. Podaj symbol i działanie ponownie.")
        return ActionPlan.model_validate_json(raw)


def _normalized(value: str) -> str:
    return " ".join(value.casefold().split())


class InstrumentResolver:
    def __init__(self, catalog: list[dict], watchlist: list[dict], portfolio: list[dict]):
        self.catalog = {item["symbol"]: item for item in catalog}
        self.items = catalog + watchlist + portfolio

    def resolve(self, action: Action) -> Action:
        query = _normalized(action.instrument_query)
        symbols = {item["symbol"] for item in self.items if item["symbol"].casefold() == query}
        if not symbols:
            symbols = {
                item["symbol"] for item in self.items
                if item.get("name") and _normalized(item["name"]) == query
            }
        if len(symbols) != 1:
            candidates = symbols or {
                item["symbol"] for item in self.items
                if item.get("name") and query in _normalized(item["name"])
            }
            hint = ", ".join(sorted(candidates)[:8])
            if not candidates:
                raise UnknownInstrument(action.instrument_query)
            raise Clarification(
                f"Nie mogę jednoznacznie rozpoznać „{action.instrument_query}”. "
                + (f"Podaj dokładny symbol: {hint}." if hint else
                   "Podaj symbol z katalogu /instruments w API; nie zgaduję tickera.")
            )
        symbol = symbols.pop()
        if action.symbol is not None and action.symbol != symbol:
            raise Clarification("Symbol planu nie odpowiada nazwie. Podaj dokładny symbol.")
        if action.type.endswith("_add") and symbol not in self.catalog:
            raise Clarification(
                f"{symbol}: najpierw zarejestruj instrument przez POST /instruments w API."
            )
        # Currency is metadata, not a model guess. Explicit user currency is preserved.
        currency = action.currency
        if action.type == "portfolio_add" and currency is None:
            currency = self.catalog.get(symbol, {}).get("currency")
        return Action.model_validate_json(json.dumps({
            **action.model_dump(mode="json"), "symbol": symbol, "currency": currency,
        }))


def prepare_plan(
    plan: ActionPlan, catalog: list[dict], watchlist: list[dict], portfolio: list[dict],
) -> ActionPlan:
    if plan.confidence < MIN_CONFIDENCE:
        raise Clarification("Nie jestem pewien intencji. Podaj działanie i dokładny symbol.")
    resolver = InstrumentResolver(catalog, watchlist, portfolio)
    actions = tuple(resolver.resolve(action) for action in plan.actions)
    missing = [
        f"{action.symbol}: {field}"
        for action in actions if action.type == "portfolio_add"
        for field in ("quantity", "avg_price", "currency")
        if getattr(action, field) is None
    ]
    # Only locally verified currency may complete a parser's missing-fields report.
    known_currencies = {
        f"actions[{i}].currency" for i, action in enumerate(actions)
        if action.currency is not None
    }
    unresolved = [field for field in plan.missing_fields if field not in known_currencies]
    if missing or unresolved:
        raise Clarification(
            "Brakuje danych: " + ", ".join(missing or unresolved)
            + ". Powtórz całe polecenie z ilością i średnią ceną, np. "
            "„kupiłem 5 akcji PKO po 51,20 PLN”. Dla przeniesienia podaj oba działania."
        )
    seen = set()
    for action in actions:
        resource = "watchlist" if action.type.startswith("watchlist") else "portfolio"
        key = (resource, action.symbol)
        if key in seen:
            raise Clarification("Sprzeczne lub powtórzone działania. Podaj prostszy plan.")
        seen.add(key)
        items = watchlist if resource == "watchlist" else portfolio
        exists = any(item["symbol"] == action.symbol for item in items)
        if action.type.endswith("_add") == exists:
            raise Clarification(
                f"{action.symbol}: {'już istnieje' if exists else 'brak wpisu'} "
                f"({resource}). Nie nadpisuję ani nie uśredniam istniejącej pozycji."
            )
    return ActionPlan(
        confidence=plan.confidence, actions=actions,
        missing_fields=(), needs_confirmation=True,
    )


def describe_action(action: Action) -> str:
    labels = {
        "watchlist_add": "Dodaj do watchlisty",
        "watchlist_remove": "Usuń z watchlisty",
        "portfolio_add": "Dodaj nową pozycję portfela",
        "portfolio_remove": "Usuń całą pozycję portfela",
    }
    text = f"{labels[action.type]}: {action.symbol}"
    if action.type == "portfolio_add":
        text += f", ilość {action.quantity}, średnia cena {action.avg_price} {action.currency}"
    return text
