"""Kopfzeilen und Inhalt der Kundenmails (Zustellbarkeit)."""
from email import message_from_string, policy
from types import SimpleNamespace

import pytest

from server.app import create_app
from server.config import Config
from server.services import email as mail


class MailConfig(Config):
    TESTING = True
    SQLALCHEMY_DATABASE_URI = "sqlite://"
    SMTP_HOST = "smtp.test"
    SMTP_PORT = 465
    SMTP_USER = "user"
    SMTP_PASSWORD = "test"
    SMTP_FROM = "Don's Café & Bistro <don@example.test>"


@pytest.fixture
def sent(monkeypatch):
    messages = []

    class FakeSMTP:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def login(self, *args):
            pass

        def sendmail(self, sender, recipients, text):
            messages.append((sender, recipients, text))

    monkeypatch.setattr(mail.smtplib, "SMTP_SSL", FakeSMTP)
    with create_app(MailConfig).app_context():
        yield messages


ORDER = SimpleNamespace(id=7, customer_name="Test", email="kunde@example.test", method="Abholung",
                        pickup_date="2027-01-15", pickup_time="11:00", total_estimate=56.0)


def test_confirmation_headers_and_signature(sent):
    mail.send_customer_confirmation(ORDER, "Don's Café & Bistro", b"%PDF-1.4")
    sender, recipients, text = sent[0]
    assert sender == "don@example.test" and recipients == ["kunde@example.test"]
    assert "<don@example.test>" in text.split("\n\n", 1)[0]  # Adresse steht unkodiert im Kopf
    msg = message_from_string(text, policy=policy.default)
    assert msg["From"].addresses[0].addr_spec == "don@example.test"
    assert msg["From"].addresses[0].display_name == "Don's Café & Bistro"
    assert msg["Subject"] == "Bestellbestätigung #7 — Don's Café & Bistro"
    assert msg["Date"].datetime is not None
    assert msg["Message-ID"].endswith("@example.test>")
    body = msg.get_body(("plain",)).get_content()
    assert "Dreieckspl. 10, 24103 Kiel" in body and "https://donscafebistro.de" in body


def test_rejection_has_signature(sent):
    mail.send_customer_rejection(ORDER, "Don's Café & Bistro")
    body = message_from_string(sent[0][2], policy=policy.default).get_body(("plain",)).get_content()
    assert "Telefon: 0178 9303643" in body


def test_sender_name_defaults_to_business(sent, monkeypatch):
    monkeypatch.setitem(mail.current_app.config, "SMTP_FROM", "don@example.test")
    mail.send_customer_rejection(ORDER, "Don's Café & Bistro")
    msg = message_from_string(sent[0][2], policy=policy.default)
    assert msg["From"].addresses[0].display_name == "Don's Café & Bistro"
