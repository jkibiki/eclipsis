"""Deterministic local layout for LLM briefing text; never calls a model.

The model writes the content, this module enforces the final Markdown layout
before the Telegram renderer. When the result looks suspicious the raw text is
returned unchanged.
"""

import re
import unicodedata

from services.logging_config import get_logger


logger = get_logger("bot")

# Canonical sections: key -> (emoji used for heading and list items, name).
SECTIONS = {
    "summary": ("📌", "Podsumowanie"),
    "done": ("✅", "Co zrobiono"),
    "risks": ("⚠️", "Ryzyka / Uwagi"),
    "next": ("🛠️", "Następne kroki"),
    "metrics": ("📎", "Metryki / Kontekst"),
}
# Heading texts recognised as canonical sections (case, diacritics, emoji and
# punctuation are ignored when matching).
SECTION_ALIASES = {
    "summary": (
        "podsumowanie", "streszczenie", "najważniejsze", "w skrócie", "wnioski",
        "kluczowe wnioski", "tl;dr", "summary", "overview",
    ),
    "done": (
        "co zrobiono", "zrobiono", "zrobione", "wykonane", "postępy",
        "done", "completed", "what was done",
    ),
    "risks": (
        "ryzyka", "ryzyko", "uwagi", "ryzyka i uwagi", "ryzyka uwagi",
        "zagrożenia", "ostrzeżenia", "risks", "risk", "warnings", "caveats",
    ),
    "next": (
        "następne kroki", "kolejne kroki", "dalsze kroki", "co dalej",
        "do zrobienia", "next steps", "action items",
    ),
    "metrics": (
        "metryki", "kontekst", "metryki i kontekst", "metryki kontekst",
        "statystyki", "metrics", "context",
    ),
}
DEFAULT_BULLET_EMOJI = "🔹"
NESTED_BULLET_EMOJI = "▫️"
# Line-leading labels whose label part is bolded: "Termin: x" -> "**Termin:** x".
BOLD_LABELS = ("Termin", "Właściciel", "Status", "Wpływ", "Priorytet")
# Whole words emphasised inline, at most MAX_KEYWORDS_PER_LINE per line.
BOLD_KEYWORDS = ("bloker", "krytyczne", "deadline", "decyzja", "ryzyko")
MAX_KEYWORDS_PER_LINE = 2
MAX_HEADING_LENGTH = 60
# Fall back to raw text when formatting keeps less of its letters/digits.
FALLBACK_MIN_CONTENT_RATIO = 0.8


def _key(text: str) -> str:
    text = unicodedata.normalize("NFKD", text.replace("ł", "l").replace("Ł", "L"))
    text = "".join(char for char in text if not unicodedata.combining(char))
    return " ".join(re.sub(r"[\W_]+", " ", text.casefold()).split())


_ALIASES = {
    _key(alias): section
    for section, aliases in SECTION_ALIASES.items()
    for alias in (*aliases, SECTIONS[section][1])
}
_FENCE = re.compile(r"^\s*(`{3,}|~{3,})")
_RULE = re.compile(r"^\s*([-*_])(?:\s*\1){2,}\s*$")
_HEADING = re.compile(r"^\s{0,3}#{1,6}(?:\s+(.*?))?\s*#*\s*$")
_BULLET = re.compile(r"^(\s*)[-*+•‣◦▪●]\s+(.*)$")
_NUMBERED = re.compile(r"^(\s*\d{1,3}[.)]\s+)(.*)$")
_LABEL_HEADING = re.compile(r"^(?:\*\*|__)?([^:*_`]{1,60}?)(?:\*\*|__)?\s*:(?:\*\*|__)?\s*(.*)$")
_BOLD_HEADING = re.compile(r"^(\*\*|__)([^*_`]{1,60})\1:?$")
_BOLD_LABEL = re.compile(
    r"^(" + "|".join(map(re.escape, BOLD_LABELS)) + r")\s*:\s*", re.IGNORECASE,
)
_KEYWORD = re.compile(
    r"(?<![\w*_\\])(" + "|".join(map(re.escape, BOLD_KEYWORDS)) + r")(?![\w*_])",
    re.IGNORECASE,
)
_PROTECTED = re.compile(
    r"`[^`\n]*`|\*\*[^*\n]+\*\*|\[[^\]\n]*\]\([^)\n]*\)|https?://\S+|\\.",
)
_STRONG = re.compile(r"(?<!\\)\*\*")
_ITEM_EMOJIS = sorted(
    {DEFAULT_BULLET_EMOJI, NESTED_BULLET_EMOJI, *(emoji for emoji, _ in SECTIONS.values())},
    key=lambda emoji: (-len(emoji), emoji),
)
_EMOJI_ITEM = re.compile(r"^(\s*(?:" + "|".join(map(re.escape, _ITEM_EMOJIS)) + r")\s+)(.*)$")


def _section(text: str) -> str | None:
    return _ALIASES.get(_key(text)) if len(text) <= MAX_HEADING_LENGTH else None


def _detect_heading(line: str) -> tuple[str | None, str] | None:
    """Return (canonical section or None, trailing content) for heading lines."""
    stripped = line.strip()
    heading = _HEADING.match(line)
    if heading:
        section = _section((heading[1] or "").strip("*_ ").rstrip(":"))
        # Non-canonical headings (e.g. the note title) stay verbatim; empty ones go.
        return section, "" if section or not heading[1] else stripped
    bold = _BOLD_HEADING.match(stripped)
    if bold and _section(bold[2]):
        return _section(bold[2]), ""
    label = _LABEL_HEADING.match(stripped)
    if label and _section(label[1]):
        return _section(label[1]), label[2].strip()
    letters = [char for char in stripped if char.isalpha()]
    if len(letters) >= 3 and stripped.upper() == stripped and _section(stripped):
        return _section(stripped), ""
    return None


def _fix_strong(text: str) -> str:
    """Drop one dangling ``**`` so a line never opens bold it cannot close."""
    if "`" in text:
        return text
    markers = list(_STRONG.finditer(text))
    if len(markers) % 2:
        last = markers[-1]
        text = text[:last.start()] + text[last.end():]
    return text


def _emphasise(text: str) -> str:
    text = _fix_strong(text)
    label = _BOLD_LABEL.match(text)
    if label:
        text = f"**{label[1]}:** {text[label.end():]}".rstrip()
    parts = []
    start = 0
    budget = MAX_KEYWORDS_PER_LINE - sum(
        bool(_KEYWORD.fullmatch(match[0][2:-2]))
        for match in _PROTECTED.finditer(text) if match[0].startswith("**")
    )

    def bold(match: re.Match) -> str:
        nonlocal budget
        if budget <= 0:
            return match[0]
        budget -= 1
        return f"**{match[0]}**"

    for protected in _PROTECTED.finditer(text):
        parts.append(_KEYWORD.sub(bold, text[start:protected.start()]))
        parts.append(protected[0])
        start = protected.end()
    parts.append(_KEYWORD.sub(bold, text[start:]))
    return "".join(parts)


def _blocks(raw: str) -> list[tuple[str, str]]:
    """Split text into (kind, markdown) blocks; kinds: heading, item, text, raw, blank."""
    lines = raw.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    blocks: list[tuple[str, str]] = []
    emoji = DEFAULT_BULLET_EMOJI
    index = 0
    while index < len(lines):
        line = lines[index]
        fence = _FENCE.match(line)
        if fence:
            # Code fences stay byte-for-byte, including unterminated ones.
            end = index + 1
            while end < len(lines) and not lines[end].lstrip().startswith(fence[1]):
                end += 1
            blocks.append(("raw", "\n".join(lines[index:end + 1])))
            index = end + 1
            continue
        if line.lstrip().startswith("|"):
            end = index
            while end < len(lines) and lines[end].lstrip().startswith("|"):
                end += 1
            blocks.append(("raw", "\n".join(lines[index:end])))
            index = end
            continue
        index += 1
        line = line.rstrip()
        if not line.strip():
            blocks.append(("blank", ""))
            continue
        if _RULE.match(line):
            blocks.append(("text", line.strip()))
            continue
        bullet = _BULLET.match(line)
        if bullet:
            if bullet[2].strip():
                marker = NESTED_BULLET_EMOJI if len(bullet[1].expandtabs(4)) >= 2 else emoji
                blocks.append(("item", f"{bullet[1]}{marker} {_emphasise(bullet[2].strip())}"))
            continue
        prefixed = _NUMBERED.match(line) or _EMOJI_ITEM.match(line)
        if prefixed:
            blocks.append(("item", prefixed[1] + _emphasise(prefixed[2])))
            continue
        heading = _detect_heading(line)
        if heading:
            section, rest = heading
            if section is None:
                emoji = DEFAULT_BULLET_EMOJI
                if rest:
                    blocks.append(("heading", rest))
                continue
            emoji, name = SECTIONS[section]
            blocks.append(("heading", f"## {emoji} {name}"))
            if rest:
                blocks.append(("text", _emphasise(rest)))
            continue
        blocks.append(("text", line if line[:1].isspace() else _emphasise(line)))
    return blocks


def _drop_empty_sections(blocks: list[tuple[str, str]]) -> list[tuple[str, str]]:
    canonical = {f"## {emoji} {name}" for emoji, name in SECTIONS.values()}
    kept = []
    for position, (kind, text) in enumerate(blocks):
        if kind == "heading" and text in canonical:
            following = next(
                (later for later, _ in blocks[position + 1:] if later != "blank"), None,
            )
            if following in {None, "heading"}:
                continue
        kept.append((kind, text))
    return kept


def _format(raw: str) -> str:
    output: list[str] = []
    previous = None
    pending_blank = False
    for kind, text in _drop_empty_sections(_blocks(raw)):
        if kind == "blank":
            pending_blank = True
            continue
        if output:
            separate = pending_blank
            if "heading" in {kind, previous}:
                separate = True
            elif kind == previous == "item":
                separate = False
            elif kind == "item" and previous == "text":
                separate = not output[-1].rstrip().endswith(":")
            elif kind == "text" and previous == "item":
                separate = not text[:1].isspace()
            if separate:
                output.append("")
        output.append(text)
        previous = kind
        pending_blank = False
    return "\n".join(output)


def _content_size(text: str) -> int:
    return sum(char.isalnum() for char in text)


def _fence_count(text: str) -> int:
    return sum(bool(_FENCE.match(line)) for line in text.splitlines())


def format_briefing(raw: str) -> str:
    """Return a consistent Markdown layout for raw briefing text, or raw on doubt."""
    if not isinstance(raw, str) or not raw.strip():
        return raw
    try:
        formatted = _format(raw)
    except Exception:  # noqa: BLE001 - presentation must never block delivery
        logger.warning("Briefing formatting failed; sending raw text", exc_info=True,
                       extra={"action": "briefing_format_fallback"})
        return raw
    if (not formatted.strip()
            or _content_size(formatted) < FALLBACK_MIN_CONTENT_RATIO * _content_size(raw)
            or _fence_count(formatted) != _fence_count(raw)):
        logger.warning("Briefing formatting looked lossy; sending raw text",
                       extra={"action": "briefing_format_fallback"})
        return raw
    return formatted
