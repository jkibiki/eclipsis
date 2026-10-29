import http.client
import io
import json
import subprocess
import sys
import urllib.error
from unittest.mock import Mock
from xml.etree import ElementTree

import pytest

from scripts import send_telegram_preview as preview
from scripts.preview_payloads import load_payload
from services.telegram_formatting import _length


@pytest.fixture
def configured(monkeypatch):
    values = {
        "TELEGRAM_BOT_TOKEN": "preview-test-token",
        "TELEGRAM_ALLOWED_USER_ID": "123456",
        "GITHUB_REF_NAME": "feature/preview",
        "GITHUB_SHA": "abcdef1234567890",
        "GITHUB_ACTOR": "owner",
        "PREVIEW_KIND": "ask",
        "PREVIEW_SCENARIO": "happy",
    }
    for name, value in values.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("GITHUB_TRIGGERING_ACTOR", raising=False)
    send = Mock()
    send.return_value.__enter__ = Mock(return_value=io.BytesIO(b'{"ok": true}'))
    send.return_value.__exit__ = Mock(return_value=False)
    monkeypatch.setattr(preview.urllib.request, "urlopen", send)
    return values, send


def test_sends_html_sample_only_to_owner(configured, monkeypatch, capsys):
    values, send = configured
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "-999")
    monkeypatch.setenv("GITHUB_REF_NAME", "feature/<b>&test")
    monkeypatch.setenv("GITHUB_TRIGGERING_ACTOR", "initiator")

    assert preview.main() == 0

    request = send.call_args.args[0]
    assert request.full_url == (
        f"https://api.telegram.org/bot{values['TELEGRAM_BOT_TOKEN']}/sendMessage"
    )
    assert request.get_method() == "POST"
    assert request.get_header("Content-type") == "application/json"
    assert send.call_args.kwargs == {"timeout": 20}
    payload = json.loads(request.data)
    assert payload["chat_id"] == values["TELEGRAM_ALLOWED_USER_ID"]
    assert payload["parse_mode"] == "HTML"
    assert payload["disable_notification"] is True
    assert payload["disable_web_page_preview"] is True
    text = payload["text"]
    assert text.startswith("🧪 PREVIEW")
    assert "Branch: <code>feature/&lt;b&gt;&amp;test</code>" in text
    assert "Commit: <code>abcdef1</code>" in text
    assert "Actor: <code>initiator</code>" in text
    assert "<b>Portfel:</b>" in text
    assert "<i>test formatowania</i>" in text
    assert len(text.encode("utf-16-le")) // 2 <= 4096
    assert values["TELEGRAM_BOT_TOKEN"] not in str(capsys.readouterr())


def test_falls_back_to_workflow_actor(configured):
    _, send = configured
    assert preview.main() == 0
    assert "Actor: <code>owner</code>" in json.loads(send.call_args.args[0].data)["text"]


@pytest.mark.parametrize("name", [
    "TELEGRAM_BOT_TOKEN", "TELEGRAM_ALLOWED_USER_ID",
    "GITHUB_REF_NAME", "GITHUB_SHA", "GITHUB_ACTOR",
])
@pytest.mark.parametrize("value", [None, "", "   "])
def test_missing_configuration_fails_before_network(configured, monkeypatch, capsys, name, value):
    _, send = configured
    if value is None:
        monkeypatch.delenv(name)
    else:
        monkeypatch.setenv(name, value)
    assert preview.main() == 1
    assert name in capsys.readouterr().err
    send.assert_not_called()


@pytest.mark.parametrize("chat_id", ["-123456", "0", "@owner", "1.5", "１２３", "123 456"])
def test_rejects_non_user_recipients(configured, monkeypatch, capsys, chat_id):
    _, send = configured
    monkeypatch.setenv("TELEGRAM_ALLOWED_USER_ID", chat_id)
    assert preview.main() == 1
    assert "positive numeric user ID" in capsys.readouterr().err
    send.assert_not_called()


@pytest.mark.parametrize("response", [b'{"ok": false}', b'{}', b'[]', b'null', b'invalid'])
def test_invalid_api_response_fails(configured, capsys, response):
    values, send = configured
    send.return_value.__enter__.return_value = io.BytesIO(response)
    assert preview.main() == 1
    output = capsys.readouterr()
    assert "Telegram API" in output.err
    assert values["TELEGRAM_BOT_TOKEN"] not in str(output)


@pytest.mark.parametrize("failure, expected", [
    ("http", "HTTP 403"),
    ("network", "network error or timeout"),
    ("timeout", "network error or timeout"),
    ("protocol", "network error or timeout"),
])
def test_transport_errors_do_not_log_token(configured, capsys, failure, expected):
    values, send = configured
    sensitive_url = f"https://api.telegram.org/bot{values['TELEGRAM_BOT_TOKEN']}/sendMessage"
    errors = {
        "http": urllib.error.HTTPError(sensitive_url, 403, sensitive_url, {}, None),
        "network": urllib.error.URLError(sensitive_url),
        "timeout": TimeoutError(sensitive_url),
        "protocol": http.client.InvalidURL(sensitive_url),
    }
    send.side_effect = errors[failure]
    assert preview.main() == 1
    output = capsys.readouterr()
    assert expected in output.err
    assert values["TELEGRAM_BOT_TOKEN"] not in str(output)
    assert not output.out


@pytest.mark.parametrize("kind", ["ask", "fx", "exposure"])
@pytest.mark.parametrize("scenario", ["happy", "missing-data"])
def test_selected_fixture_matches_production_delivery(configured, monkeypatch, kind, scenario):
    from telegram_bot import (
        _format_currency_report, handle_message,
    )
    from test_telegram_bot import FakeTelegram, telegram_message
    from test_telegram_fx import ReportBackend

    _, send = configured
    monkeypatch.setenv("PREVIEW_KIND", kind)
    monkeypatch.setenv("PREVIEW_SCENARIO", scenario)
    sample = load_payload(kind, scenario)
    if kind == "ask":
        expected = preview.format_ask_messages(sample)
        mode = "HTML"
    else:
        assert _format_currency_report is preview._format_currency_report
        telegram = FakeTelegram()
        handle_message(telegram_message(f"/{kind}"), 42, ReportBackend(sample), telegram)
        # /fx may send a plain refresh status before the HTML report chunks.
        expected = [
            text for _, text in telegram.messages
            if kind != "fx" or text.startswith("<pre>")
        ]
        mode = next(mode for mode in telegram.parse_modes if mode) if kind == "fx" else telegram.parse_modes[0]

        def forbidden(*args, **kwargs):
            pytest.fail("Currency reports must not use the ask Markdown formatter")

        monkeypatch.setattr(preview, "format_ask_messages", forbidden)

    assert preview.main() == 0
    messages = [json.loads(call.args[0].data) for call in send.call_args_list]
    assert [message["text"].split("\n\n", 1)[1] for message in messages] == expected
    assert all(message.get("parse_mode") == mode for message in messages)
    for message in messages:
        text = message["text"]
        assert kind in text and scenario in text
        assert message["chat_id"] == "123456"
        assert message["disable_notification"] is True
        assert _length(text) <= 3900
        if mode == "HTML":
            ElementTree.fromstring(f"<root>{text}</root>")
    combined = "\n".join(message["text"] for message in messages)
    if kind == "fx":
        assert "Kursy FX — zmiana względem poprzedniego dnia" in combined
        assert ("+0,25%" if scenario == "happy" else "brak danych") in combined
    if scenario == "missing-data":
        if kind == "ask":
            assert "brak danych" in combined
        else:
            assert "Raport niepełny" in combined
            assert "Brakujące kursy FX: USD/PLN" in combined
            assert "missing_price, missing_fx" in combined
            assert "MISSING" in combined
    elif kind == "exposure":
        assert "udział: 100,00%" in combined
    elif kind == "fx":
        assert "<pre>" in combined and "Fikcyjny &amp;" in combined


@pytest.mark.parametrize("kind,scenario", [
    ("../fx", "happy"), ("FX", "happy"), ("", "happy"), ("unknown", "happy"),
    ("fx", "../happy"), ("fx", ""), ("ask", "unknown"), ("fx; echo unsafe", "happy"),
])
def test_invalid_selection_fails_before_network(configured, monkeypatch, capsys, kind, scenario):
    _, send = configured
    monkeypatch.setenv("PREVIEW_KIND", kind)
    monkeypatch.setenv("PREVIEW_SCENARIO", scenario)
    assert preview.main() == 1
    assert "Invalid preview kind/scenario" in capsys.readouterr().err
    send.assert_not_called()


def test_defaults_and_fixture_paths_are_independent_of_cwd(configured, monkeypatch, tmp_path):
    monkeypatch.delenv("PREVIEW_KIND")
    monkeypatch.delenv("PREVIEW_SCENARIO")
    monkeypatch.chdir(tmp_path)
    assert preview.main() == 0
    assert load_payload("fx", "happy")["positions"][0]["symbol"] == "DEMO"
    sample = load_payload("fx", "happy")
    sample["positions"].clear()
    assert load_payload("fx", "happy")["positions"]


@pytest.mark.parametrize("kind", ["ask", "fx", "exposure"])
def test_long_previews_reserve_header_space_and_preserve_production_format(
    configured, monkeypatch, kind,
):
    _, send = configured
    monkeypatch.setenv("PREVIEW_KIND", kind)
    monkeypatch.setenv("GITHUB_REF_NAME", "feature/<&😀>" * 25)
    monkeypatch.setenv("GITHUB_TRIGGERING_ACTOR", "actor<&😀>\nspoofed")
    sample = load_payload(kind, "happy")
    if kind == "ask":
        sample = ("### Dane fikcyjne\n\n**Portfel:** 😀<&> 123 PLN\n\n" * 200)
    else:
        sample["positions"] *= 200
        sample["positions"][0]["symbol"] = "DEMO<&😀>"
    monkeypatch.setattr(preview, "load_payload", lambda *args: sample)

    # Each call needs its own response stream.
    def response(*args, **kwargs):
        context = Mock()
        context.__enter__ = Mock(return_value=io.BytesIO(b'{"ok": true}'))
        context.__exit__ = Mock(return_value=False)
        return context

    send.side_effect = response
    assert preview.main() == 0
    assert send.call_count > 1
    bodies = []
    for call in send.call_args_list:
        message = json.loads(call.args[0].data)
        text = message["text"]
        assert _length(text) <= 3900
        assert text.startswith("🧪 PREVIEW — TEST")
        assert "Method:" in text and kind in text
        assert "\nspoofed" not in text
        body = text.split("\n\n", 1)[1]
        if kind != "exposure":
            root = ElementTree.fromstring(f"<root>{text}</root>")
            if kind == "fx":
                assert root.find("pre") is not None
                assert body.startswith("<pre>") and body.endswith("</pre>")
                body = root.find("pre").text
        else:
            assert "parse_mode" not in message
        bodies.append(body)
    if kind == "exposure":
        assert "".join(bodies) == preview._format_currency_report(sample, kind)
    elif kind == "fx":
        assert "\n".join(bodies) == preview._format_currency_report(sample, kind)
    else:
        assert sum(body.count("<b>Portfel:</b>") for body in bodies) == 200


def test_excessive_metadata_fails_before_network(configured, monkeypatch, capsys):
    _, send = configured
    monkeypatch.setenv("GITHUB_REF_NAME", "😀<&>" * 1000)
    assert preview.main() == 1
    assert "metadata is too long" in capsys.readouterr().err
    send.assert_not_called()


def test_fx_chunking_splits_long_lines_without_breaking_entities_or_unicode():
    text = "😀<&>'\"" * 2000
    chunks = preview._currency_report_html_chunks(text, limit=200)
    assert len(chunks) > 1
    assert all(_length(chunk) <= 200 for chunk in chunks)
    assert "".join(ElementTree.fromstring(chunk).text for chunk in chunks) == text


def test_preview_imports_and_renders_with_stdlib_only():
    result = subprocess.run(
        [
            sys.executable, "-S", "-c",
            "from scripts import send_telegram_preview as p; "
            "from scripts.preview_payloads import PAYLOADS; "
            "import sys; "
            "assert 'telegram_bot' not in sys.modules; "
            "assert 'main' not in sys.modules; "
            "assert 'services.fx_reports' not in sys.modules; "
            "assert 'services.llm' not in sys.modules; "
            "assert all(p.load_payload(k, s) for k, s in PAYLOADS); "
            "assert p._format_currency_report(p.load_payload('fx', 'happy'), 'fx')",
        ],
        cwd=preview.__file__.rsplit("/scripts/", 1)[0],
        capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr
