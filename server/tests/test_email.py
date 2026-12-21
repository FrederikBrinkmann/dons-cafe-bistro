"""Kopfzeilen und Inhalt der Kundenmails (Zustellbarkeit)."""
from datetime import date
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


LONG = SimpleNamespace(id=1234, customer_name="Anna", email="events@example.test", phone="", method="Lieferung",
                       pickup_date="2027-02-03", pickup_time="09:30", total_estimate=2523.5, delivery_fee=50.0,
                       address="Sophienblatt 20, 24114 Kiel", message="",
                       items=lambda: [{"name": "Cheddar", "qty": 200, "unit_price": 8.0},
                                      {"name": "Fritz-Kola", "qty": 247, "unit_price": 3.5}])


def _body(text):
    return message_from_string(text, policy=policy.default).get_body(("plain",)).get_content()


def test_mails_use_german_amounts_and_dates(sent):
    mail.send_customer_confirmation(LONG, "Don's Café & Bistro", b"%PDF-1.4")
    mail.send_customer_receipt(LONG, "Don's Café & Bistro")
    mail.current_app.config["STORE_NOTIFICATION_EMAIL"] = "laden@example.test"
    mail.send_store_notification_fallback(LONG, "Don's Café & Bistro")
    for _, _, text in sent:
        body = _body(text)
        assert "2.523,50 €" in body and "03.02.2027" in body, body
        assert "2523.50" not in body and "2027-02-03" not in body
    assert "Lieferung am 03.02.2027 um 09:30 Uhr" in _body(sent[0][2])
    assert "- 200x Cheddar: 1.600,00 €" in _body(sent[1][2])


def test_invoice_copy_is_bcc_only(sent):
    mail.send_customer_confirmation(ORDER, "Don's Café & Bistro", b"%PDF-1.4", bcc=["buchhaltung@example.test"])
    _, recipients, text = sent[0]
    assert recipients == ["kunde@example.test", "buchhaltung@example.test"]
    msg = message_from_string(text, policy=policy.default)
    assert msg["To"] == "kunde@example.test" and msg["Bcc"] is None and "buchhaltung" not in text


def test_payment_sentence_follows_the_invoice_data(sent):
    transfer = SimpleNamespace(bank_transfer=True, gross_total=56, due_date=date(2027, 1, 4), number="RE-00007")
    mail.send_customer_confirmation(ORDER, "Don's Café & Bistro", b"%PDF-1.4", None, data=transfer)
    mail.send_customer_confirmation(ORDER, "Don's Café & Bistro", b"%PDF-1.4", None,
                                    data=SimpleNamespace(bank_transfer=False, gross_total=56))
    assert "Bitte überweise 56,00 € bis zum 04.01.2027" in _body(sent[0][2])
    assert "Bezahlt wird bei der Abholung." in _body(sent[1][2]) and "überweise" not in _body(sent[1][2])
