"""Render a conservative Markdown subset as escaped Telegram HTML."""

import html
import re
import string


_INLINE = re.compile(
    r"\\([" + re.escape(string.punctuation) + r"])|"
    r"`([^`\n]+)`|\*\*([^*\n]+)\*\*|\[([^\]\n]+)\]\((https?://[^\s)]+)\)|\*([^*\n]+)\*"
)


def escape_markdown(text: str) -> str:
    """Keep display metadata literal in Markdown and the Telegram renderer."""
    return re.sub(r"([\\`*_{}\[\]()<>#+!|~&-])", r"\\\1", text)


def _length(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def _inline(text: str) -> str:
    parts = []
    start = 0
    for match in _INLINE.finditer(text):
        parts.append(html.escape(text[start:match.start()]))
        literal, code, bold, label, url, italic = match.groups()
        if literal is not None:
            parts.append(html.escape(literal))
        elif code is not None:
            parts.append(f"<code>{html.escape(code)}</code>")
        elif bold is not None:
            parts.append(f"<b>{html.escape(bold)}</b>")
        elif italic is not None:
            parts.append(f"<i>{html.escape(italic)}</i>")
        else:
            parts.append(f'<a href="{html.escape(url, quote=True)}">{html.escape(label)}</a>')
        start = match.end()
    parts.append(html.escape(text[start:]))
    return "".join(parts)


def format_ask_messages(text: str, limit: int = 3900) -> list[str]:
    """Return independently valid HTML chunks, bounded even before entity parsing."""
    if limit < 100:
        raise ValueError("Telegram formatting limit must be at least 100")
    chunks = []
    current = ""
    in_code = False
    continuation = False
    for raw in text.splitlines():
        if raw.strip().startswith("```"):
            in_code = not in_code
            continue
        if not in_code and re.fullmatch(r"\s*(?:-{3,}|\*{3,}|_{3,})\s*", raw):
            continue
        heading = None if in_code else re.match(r"^\s*#{1,6}\s+(.+)$", raw)
        line = heading[1] if heading else raw
        if not in_code:
            line = re.sub(r"^(\s*)[*+-]\s+", r"\1• ", line)
        # Bound raw segments so escaping cannot overflow a message, even for '&'.
        while line:
            size = min(len(line), limit - 40)
            while _length(html.escape(line[:size])) + 40 > limit:
                size //= 2
            if size < len(line):
                boundary = line.rfind(" ", 0, size)
                if boundary > 0:
                    size = boundary + 1
                # Do not separate a Markdown escape from its literal character.
                if (size - len(line[:size].rstrip("\\"))) % 2:
                    size -= 1
            segment, line = line[:size], line[size:]
            rendered = (
                f"<code>{html.escape(segment)}</code>" if in_code
                else _inline(segment)
            )
            if heading:
                rendered = f"<b>{rendered.replace('<b>', '').replace('</b>', '')}</b>"
            separator = "\n" if current and not continuation else ""
            if _length(current + separator + rendered) > limit:
                chunks.append((current, True))
                current = ""
                separator = ""
            current += separator + rendered
            continuation = bool(line)
            if continuation:
                chunks.append((current, False))
                current = ""
        if not raw.strip() and current:
            # Prefer paragraph boundaries over splitting sentences or markup.
            chunks.append((current, True))
            current = ""
    if current:
        chunks.append((current, True))
    # Combine complete paragraphs where possible.
    messages = []
    previous_paragraph = False
    for chunk, paragraph in chunks:
        if messages and previous_paragraph and _length(messages[-1] + "\n\n" + chunk) <= limit:
            messages[-1] += "\n\n" + chunk
        else:
            messages.append(chunk)
        previous_paragraph = paragraph
    return messages
