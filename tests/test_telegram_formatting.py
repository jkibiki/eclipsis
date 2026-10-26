from html.parser import HTMLParser

from services.telegram_formatting import escape_markdown, format_ask_messages


def test_markdown_is_rendered_and_arbitrary_html_escaped():
    result = "\n".join(format_ask_messages(
        "### **Tytuł**\n\n* **Punkty:** 60 < 100 & więcej\n---\n"
        "[Źródło](https://example.com/?a=1&b=2)\n<script>x</script>\n`a < b`"
    ))
    assert "<b>Tytuł</b>" in result
    assert "• <b>Punkty:</b> 60 &lt; 100 &amp; więcej" in result
    assert 'href="https://example.com/?a=1&amp;b=2"' in result
    assert "&lt;script&gt;" in result
    assert "<code>a &lt; b</code>" in result
    assert "---" not in result


def test_long_messages_preserve_content_and_have_balanced_tags():
    text = "### Nagłówek\n\n" + ("**Test** & < > 😀\n" * 1200)
    messages = format_ask_messages(text)

    class Parser(HTMLParser):
        def __init__(self):
            super().__init__()
            self.stack = []

        def handle_starttag(self, tag, attrs):
            self.stack.append(tag)

        def handle_endtag(self, tag):
            assert self.stack.pop() == tag

    assert len(messages) > 1
    assert sum(message.count("<b>Test</b>") for message in messages) == 1200
    for message in messages:
        assert len(message.encode("utf-16-le")) // 2 <= 3900
        parser = Parser()
        parser.feed(message)
        assert not parser.stack


def test_code_blocks_keep_markdown_literal_and_unsafe_links_are_not_links():
    result = "\n".join(format_ask_messages(
        "```python\n# heading\n* x < y\n```\n[bad](javascript:alert)"
    ))
    assert "<code># heading</code>" in result
    assert "<code>* x &lt; y</code>" in result
    assert "<a " not in result


def test_escaped_metadata_stays_literal_across_message_boundaries():
    text = ("`*[x](https://example.com)<b>&\\😀" * 80)
    messages = format_ask_messages(escape_markdown(text), limit=100)

    class Parser(HTMLParser):
        def __init__(self):
            super().__init__()
            self.text = ""

        def handle_starttag(self, tag, attrs):
            raise AssertionError(f"Unexpected markup: {tag}")

        def handle_data(self, data):
            self.text += data

    restored = []
    for message in messages:
        assert len(message.encode("utf-16-le")) // 2 <= 100
        parser = Parser()
        parser.feed(message)
        restored.append(parser.text)
    assert "".join(restored) == text
