from email import message_from_string

from server.services.email import build_message


def _cfg(**kw):
    cfg = {"SMTP_FROM": "don@donscafebistro.de"}
    cfg.update(kw)
    return cfg


def test_headers_for_spam_filters():
    msg = build_message("Test", ["kunde@example.com"], "Hallo", None, _cfg())
    parsed = message_from_string(msg.as_string())
    assert parsed["Date"]
    assert parsed["Message-ID"].endswith("@donscafebistro.de>")
    assert "don@donscafebistro.de" in parsed["From"]
    assert parsed["From"] != "don@donscafebistro.de"  # mit Anzeigename
    assert parsed["Reply-To"] == "don@donscafebistro.de"


def test_existing_display_name_is_kept():
    msg = build_message("Test", ["k@example.com"], "x", None,
                        _cfg(SMTP_FROM="Don <don@donscafebistro.de>"))
    assert msg["From"] == "Don <don@donscafebistro.de>"
