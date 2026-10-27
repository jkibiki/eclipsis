import http.client
import io
import json
import urllib.error
from unittest.mock import Mock

import pytest

from scripts import send_telegram_preview as preview


@pytest.fixture
def configured(monkeypatch):
    values = {
        "TELEGRAM_BOT_TOKEN": "preview-test-token",
        "TELEGRAM_ALLOWED_USER_ID": "123456",
        "GITHUB_REF_NAME": "feature/preview",
        "GITHUB_SHA": "abcdef1234567890",
        "GITHUB_ACTOR": "owner",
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
