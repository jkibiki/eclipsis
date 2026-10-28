"""Load only deterministic, fictional preview fixtures, never application services."""

import json
from pathlib import Path


FIXTURES = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "preview"
PAYLOADS = {
    ("ask", "happy"): "ask_happy.txt",
    ("ask", "missing-data"): "ask_missing-data.txt",
    ("fx", "happy"): "fx_happy.json",
    ("fx", "missing-data"): "fx_missing-data.json",
    ("exposure", "happy"): "exposure_happy.json",
    ("exposure", "missing-data"): "exposure_missing-data.json",
}


def load_payload(kind: str, scenario: str) -> dict | str:
    filename = PAYLOADS.get((kind, scenario))
    if filename is None:
        raise ValueError("Invalid preview kind/scenario; use ask|fx|exposure and happy|missing-data.")
    try:
        text = (FIXTURES / filename).read_text(encoding="utf-8")
        payload = text if kind == "ask" else json.loads(text)
    except (OSError, ValueError):
        raise ValueError("Could not load preview fixture.") from None
    if kind != "ask" and not isinstance(payload, dict):
        raise ValueError("Currency preview fixture must be a JSON object.")
    return payload
