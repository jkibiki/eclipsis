"""Reload operator-editable prompt templates without executing their content."""

import os
import tomllib
from pathlib import Path
from string import Template

from .base import ServiceError


PROJECT_ROOT = Path(__file__).resolve().parents[2]


def render_prompt(name: str, **values: str) -> str:
    configured = os.getenv("ECLIPSIS_PROMPTS_FILE", "").strip()
    try:
        path = Path(configured).expanduser() if configured else Path("config/prompts.toml")
        if not path.is_absolute():
            path = PROJECT_ROOT / path
        with path.open("r", encoding="utf-8-sig") as source:
            configuration = tomllib.loads(source.read())
        prompts = configuration.get("prompts")
        text = prompts.get(name) if isinstance(prompts, dict) else None
        if not isinstance(text, str) or not text.strip():
            raise ValueError("Prompt template is missing or empty")
        template = Template(text)
        if not template.is_valid() or set(template.get_identifiers()) != set(values):
            raise ValueError("Prompt placeholders do not match required values")
        return template.substitute(values).strip()
    except (OSError, UnicodeError, ValueError, KeyError, RuntimeError) as exc:
        raise ServiceError(
            f"Cannot load prompt template: {name}", "configuration",
            component="PromptConfiguration",
            cause="Sprawdz plik promptow, sekcje [prompts] i wymagane znaczniki $",
        ) from exc