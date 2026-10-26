from html.parser import HTMLParser

import pytest

import briefing.formatting as formatting
from briefing.formatting import format_briefing
from services.telegram_formatting import format_ask_messages


MIXED = """# Briefing Apple AAPL   

AAPL, 17.10.2026: kurs spadł o 2%.



## Podsumowanie
* Akcje spadły po publikacji danych.  
• Wolumen był wyższy niż średnia.

- Sektor technologiczny słabszy.
  - Największy spadek w półprzewodnikach.
### Next steps
+ Obserwować wyniki kwartalne.
"""


def test_mixed_bullets_and_headings_get_canonical_layout():
    assert format_briefing(MIXED) == """# Briefing Apple AAPL

AAPL, 17.10.2026: kurs spadł o 2%.

## 📌 Podsumowanie

📌 Akcje spadły po publikacji danych.
📌 Wolumen był wyższy niż średnia.
📌 Sektor technologiczny słabszy.
  ▫️ Największy spadek w półprzewodnikach.

## 🛠️ Następne kroki

🛠️ Obserwować wyniki kwartalne."""


@pytest.mark.parametrize("heading,expected", [
    ("Podsumowanie:", "## 📌 Podsumowanie"),
    ("**Ryzyka:**", "## ⚠️ Ryzyka / Uwagi"),
    ("Uwagi", None),
    ("RYZYKA", "## ⚠️ Ryzyka / Uwagi"),
    ("Następne kroki:", "## 🛠️ Następne kroki"),
    ("Nastepne kroki:", "## 🛠️ Następne kroki"),
    ("CO ZROBIONO", "## ✅ Co zrobiono"),
    ("### Metryki", "## 📎 Metryki / Kontekst"),
    ("## ⚠️ Ryzyka / Uwagi", "## ⚠️ Ryzyka / Uwagi"),
])
def test_polish_section_labels_are_detected(heading, expected):
    lines = format_briefing(f"Wstęp.\n{heading}\n- Punkt pierwszy").splitlines()
    if expected is None:
        assert "## " not in "\n".join(lines)
        return
    assert expected in lines
    emoji = expected.split()[1]
    assert lines[-1] == f"{emoji} Punkt pierwszy"
    assert lines[lines.index(expected) - 1] == lines[lines.index(expected) + 1] == ""


def test_inline_section_label_keeps_its_text():
    assert format_briefing("Ryzyka: wysoka zmienność kursu") == (
        "## ⚠️ Ryzyka / Uwagi\n\nwysoka zmienność kursu"
    )


def test_labels_are_bolded_only_at_line_start():
    result = format_briefing(
        "Status: w toku\n- Termin: piątek\nWłaściciel: zespół\n"
        "1. Priorytet: wysoki\nWpływ:\nNowy Status: bez zmian\n**Status:** gotowe"
    )
    assert result.splitlines() == [
        "**Status:** w toku",
        "",
        "🔹 **Termin:** piątek",
        "",
        "**Właściciel:** zespół",
        "",
        "1. **Priorytet:** wysoki",
        "",
        "**Wpływ:**",
        "Nowy Status: bez zmian",
        "**Status:** gotowe",
    ]


def test_keywords_are_bolded_conservatively_as_whole_words():
    result = format_briefing(
        "To krytyczne: decyzja zarządu, ryzyko i deadline.\n"
        "Ryzykowne, bezdecyzyjne, `ryzyko`, [ryzyko](https://example.com/ryzyko), *ryzyko*."
    )
    assert result.splitlines() == [
        "To **krytyczne**: **decyzja** zarządu, ryzyko i deadline.",
        "Ryzykowne, bezdecyzyjne, `ryzyko`, [ryzyko](https://example.com/ryzyko), *ryzyko*.",
    ]


def test_code_fences_and_tables_are_preserved_verbatim():
    fence = "```python\n- not a bullet   \nRYZYKA:\n\n\n\nStatus: x  \n```"
    table = "| Status: | - ryzyko |\n|---|---|\n| * a | b |"
    result = format_briefing(f"## Ryzyka\n- Punkt\n\n{fence}\n\n{table}\n- Po tabeli")
    assert fence in result
    assert table in result
    assert result.startswith("## ⚠️ Ryzyka / Uwagi\n\n⚠️ Punkt\n\n```python")
    assert result.endswith("⚠️ Po tabeli")


def test_unterminated_fence_keeps_rest_verbatim():
    raw = "Wstęp\n```\n- a\n\n\n\nRYZYKA"
    assert format_briefing(raw) == raw


def test_spacing_is_normalised_and_lists_are_compact():
    result = format_briefing("A  \n\n\n\n\nB\n\n- x\n\n\n- y\nC")
    assert result == "A\n\nB\n\n🔹 x\n🔹 y\n\nC"


@pytest.mark.parametrize(("raw", "expected"), [
    ("Wstęp:\n- Punkt", ["Wstęp:", "", "🔹 Punkt"]),
    ("Wstęp\n\n\n- Punkt", ["Wstęp", "", "🔹 Punkt"]),
    ("Wstęp\n- Punkt pierwszy\n- Punkt drugi", [
        "Wstęp", "", "🔹 Punkt pierwszy", "🔹 Punkt drugi",
    ]),
])
def test_bullet_list_has_exactly_one_blank_line_before_first_item(raw, expected):
    assert format_briefing(raw).splitlines() == expected


def test_empty_sections_and_dangling_bold_are_removed():
    result = format_briefing(
        "## Podsumowanie\n\n## Ryzyka\n- **Bloker brak danych o kursie zamknięcia z wczorajszej sesji"
    )
    assert result == (
        "## ⚠️ Ryzyka / Uwagi\n\n⚠️ **Bloker** brak danych o kursie zamknięcia z wczorajszej sesji"
    )


def test_formatting_is_idempotent():
    once = format_briefing(MIXED + "\nStatus: krytyczne ryzyko, decyzja i deadline\n")
    assert format_briefing(once) == once


def test_formatting_is_deterministic_for_the_same_input():
    raw = MIXED + "\nStatus: krytyczne ryzyko, decyzja i deadline\n"
    assert format_briefing(raw) == format_briefing(raw)


@pytest.mark.parametrize("raw", ["", "   \n", None])
def test_empty_input_is_returned_unchanged(raw):
    assert format_briefing(raw) == raw


def test_falls_back_to_raw_when_formatter_fails(monkeypatch):
    def broken(raw):
        raise RuntimeError("boom")

    monkeypatch.setattr(formatting, "_format", broken)
    assert format_briefing("- Raw") == "- Raw"


@pytest.mark.parametrize("formatted", ["", "  \n", "## 📌 Podsumowanie\n\nkrótko", "```\nA long raw text"])
def test_falls_back_to_raw_when_result_is_empty_lossy_or_malformed(monkeypatch, formatted):
    raw = "- A long raw text that should never be silently shortened."
    monkeypatch.setattr(formatting, "_format", lambda text: formatted)
    assert format_briefing(raw) == raw


def test_formatted_briefing_renders_as_balanced_telegram_html():
    text = format_briefing(MIXED + "\nRyzyka:\n- Status: krytyczne & <b>niepewne</b>\n")

    class Parser(HTMLParser):
        def __init__(self):
            super().__init__()
            self.stack = []

        def handle_starttag(self, tag, attrs):
            assert tag == "b"
            self.stack.append(tag)

        def handle_endtag(self, tag):
            assert self.stack.pop() == tag

    rendered = "\n".join(format_ask_messages(text))
    parser = Parser()
    parser.feed(rendered)
    assert not parser.stack
    assert "<b>📌 Podsumowanie</b>" in rendered
    assert "⚠️ <b>Status:</b> <b>krytyczne</b> &amp; &lt;b&gt;niepewne&lt;/b&gt;" in rendered
    assert "• " not in rendered
