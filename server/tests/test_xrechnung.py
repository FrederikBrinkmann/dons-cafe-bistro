import os
import base64
import json
from types import SimpleNamespace
from xml.etree import ElementTree as ET

import pytest

from server.app import create_app
from server.config import Config
from server.extensions import db
from server.models import Order
from server.services.xrechnung import InvoiceValidationError, ValidatorUnavailable, build_invoice, validate_official


def sample():
    return {
        "reviewed": True, "reviewed_total": "5.53",
        "invoice_id": "TEST-2026-001", "issue_date": "2026-12-01",
        "due_date": "2026-12-15", "delivery_date": "2026-12-01",
        "buyer_reference": "TEST-REFERENCE",
        "seller_name": "Musterverkäufer GmbH", "seller_street": "Musterstraße 1",
        "seller_city": "Berlin", "seller_postcode": "10115", "seller_email": "seller@example.org",
        "seller_contact": "Test Kontakt", "seller_phone": "030123456",
        "seller_tax_id": "DE123456789", "seller_tax_id_type": "VAT",
        "buyer_name": "Musterkäufer GmbH", "buyer_street": "Beispielstraße 2",
        "buyer_city": "Berlin", "buyer_postcode": "10117", "buyer_email": "buyer@example.org",
        "iban": "DE89370400440532013000",
        "lines": [
            {"name": "Testposition A", "quantity": "3", "price": "0.05", "rate": "19"},
            {"name": "Testposition B", "quantity": "2.5", "price": "2.00", "rate": "7"},
        ],
    }


def test_missing_fields_and_invalid_numbers_are_field_errors():
    data = sample()
    data["buyer_reference"] = ""
    data["iban"] = "DE89370400440532013001"
    data["lines"][0]["price"] = "NaN"
    with pytest.raises(InvoiceValidationError) as exc:
        build_invoice(data)
    assert {"buyer_reference", "iban", "lines.0.price"} <= exc.value.errors.keys()


def test_review_is_required():
    data = sample()
    data["reviewed"] = False
    with pytest.raises(InvoiceValidationError) as exc:
        build_invoice(data)
    assert "reviewed" in exc.value.errors


def test_stale_reviewed_total_rejected():
    data = sample()
    data["reviewed_total"] = "0.00"
    with pytest.raises(InvoiceValidationError) as exc:
        build_invoice(data)
    assert "reviewed_total" in exc.value.errors


@pytest.mark.parametrize("value", ["-1", "0", "1.0001", "Infinity"])
def test_invalid_quantities_are_rejected(value):
    data = sample()
    data["lines"][0]["quantity"] = value
    with pytest.raises(InvoiceValidationError) as exc:
        build_invoice(data)
    assert "lines.0.quantity" in exc.value.errors


def test_more_than_30_lines_are_rejected():
    data = sample()
    data["lines"] *= 16
    with pytest.raises(InvoiceValidationError) as exc:
        build_invoice(data)
    assert "lines" in exc.value.errors


def test_seller_identifier_required_with_tax_number():
    data = sample()
    data["seller_tax_id_type"] = "FC"
    with pytest.raises(InvoiceValidationError) as exc:
        build_invoice(data)
    assert "seller_id" in exc.value.errors


def test_decimal_rounding_and_tax_breakdown():
    root = ET.fromstring(build_invoice(sample()))
    ns = {"cbc": "urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2",
          "cac": "urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2"}
    assert root.findtext("cac:LegalMonetaryTotal/cbc:TaxExclusiveAmount", namespaces=ns) == "5.15"
    assert root.findtext("cac:TaxTotal/cbc:TaxAmount", namespaces=ns) == "0.38"
    assert root.findtext("cac:LegalMonetaryTotal/cbc:PayableAmount", namespaces=ns) == "5.53"
    data = sample()
    data["lines"][0].update(quantity="0.5", price="0.01")
    root = ET.fromstring(build_invoice(data, require_review=False))
    assert root.findtext("cac:InvoiceLine/cbc:LineExtensionAmount", namespaces=ns) == "0.01"


@pytest.fixture
def operator_client():
    class TestConfig(Config):
        TESTING = True
        SQLALCHEMY_DATABASE_URI = "sqlite://"
        XRECHNUNG_USER = "operator"
        XRECHNUNG_PASSWORD = "only-a-synthetic-test-password"
        XRECHNUNG_VALIDATOR_JAR = ""
        XRECHNUNG_SCENARIOS = ""
    return create_app(TestConfig).test_client()


def _auth():
    token = base64.b64encode(b"operator:only-a-synthetic-test-password").decode()
    return {"Authorization": f"Basic {token}"}


def test_preview_shows_server_calculated_totals(operator_client):
    response = operator_client.post("/xrechnung/preview", json=sample(), headers=_auth())
    assert response.status_code == 200
    assert response.json["gross"] == "5.53"
    assert response.json["taxes"] == [
        {"rate": "7", "net": "5.00", "tax": "0.35"},
        {"rate": "19", "net": "0.15", "tax": "0.03"},
    ]


def test_confirmed_order_draft_excludes_unreviewed_invoice_facts(operator_client):
    with operator_client.application.app_context():
        order = Order(customer_name="Synthetic buyer", email="buyer@example.org",
                      method="Abholung", pickup_date="2030-01-01", items_json=json.dumps([
                          {"name": "Synthetic item", "qty": 2, "unit_price": 99.0},
                          {"name": "On request", "qty": 1, "unit_price": None}]),
                      total_estimate=198.0, delivery_fee=50.0, agb_accepted=True,
                      status="bestaetigt")
        db.session.add(order)
        db.session.commit()
        order_id = str(order.id)
    assert operator_client.post("/xrechnung/draft", json={"order_id": order_id}).status_code == 401
    response = operator_client.post("/xrechnung/draft", json={"order_id": order_id}, headers=_auth())
    assert response.status_code == 200
    assert response.json == {"buyer_name": "Synthetic buyer",
                             "lines": [{"name": "Synthetic item", "quantity": "2"},
                                       {"name": "On request", "quantity": "1"}]}
    assert response.headers["Cache-Control"] == "no-store"
    with operator_client.application.app_context():
        db.session.get(Order, int(order_id)).status = "neu"
        db.session.commit()
    assert operator_client.post("/xrechnung/draft", json={"order_id": order_id}, headers=_auth()).status_code == 404


def test_operator_auth_and_fail_closed_validator(operator_client):
    assert operator_client.get("/xrechnung/").status_code == 401
    assert operator_client.get("/xrechnung/", headers=_auth()).status_code == 200
    response = operator_client.post("/xrechnung/export", json=sample(), headers=_auth())
    assert response.status_code == 503
    assert response.is_json
    assert "Validator" in response.json["errors"]["form"]


def test_export_rejects_invalid_input_without_validator(operator_client):
    data = sample()
    data["buyer_name"] = ""
    response = operator_client.post("/xrechnung/export", json=data, headers=_auth())
    assert response.status_code == 400
    assert "buyer_name" in response.json["errors"]


def test_export_only_after_validator_accepts(operator_client, monkeypatch):
    seen = []
    monkeypatch.setattr("server.routes.xrechnung.validate_official", seen.append)
    response = operator_client.post("/xrechnung/export", json=sample(), headers=_auth())
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert response.mimetype == "application/xml"
    assert seen == [response.data]


def test_validator_cannot_succeed_without_official_report(operator_client, monkeypatch, tmp_path):
    jar = tmp_path / "validator.jar"
    scenarios = tmp_path / "scenarios.xml"
    jar.touch()
    scenarios.touch()
    operator_client.application.config.update(XRECHNUNG_VALIDATOR_JAR=str(jar),
                                              XRECHNUNG_SCENARIOS=str(scenarios))
    monkeypatch.setattr("server.services.xrechnung.subprocess.run", lambda *args, **kwargs: SimpleNamespace(returncode=0))
    response = operator_client.post("/xrechnung/export", json=sample(), headers=_auth())
    assert response.status_code == 503


@pytest.mark.skipif(not os.getenv("KOSIT_TEST_JAR") or not os.getenv("KOSIT_TEST_SCENARIOS"),
                    reason="Official KoSIT validator not configured")
def test_official_validator_accepts_synthetic_invoice():
    class TestConfig(Config):
        TESTING = True
        SQLALCHEMY_DATABASE_URI = "sqlite://"
        XRECHNUNG_VALIDATOR_JAR = os.environ["KOSIT_TEST_JAR"]
        XRECHNUNG_SCENARIOS = os.environ["KOSIT_TEST_SCENARIOS"]

    with create_app(TestConfig).app_context():
        validate_official(build_invoice(sample()))
        tax_number = sample()
        tax_number.update(seller_tax_id_type="FC", seller_tax_id="12/345/67890",
                          seller_id="TEST-SELLER-001")
        tax_number["lines"][0].update(quantity="0.5", price="0.01")
        tax_number["reviewed_total"] = "5.36"
        validate_official(build_invoice(tax_number))
        invalid = build_invoice(sample()).replace(b"<cbc:BuyerReference>TEST-REFERENCE</cbc:BuyerReference>", b"")
        with pytest.raises(ValidatorUnavailable, match="BR-DE-15"):
            validate_official(invalid)

    app = create_app(TestConfig)
    app.config.update(XRECHNUNG_USER="operator", XRECHNUNG_PASSWORD="only-a-synthetic-test-password")
    response = app.test_client().post("/xrechnung/export", json=sample(), headers=_auth())
    assert response.status_code == 200
    assert response.mimetype == "application/xml"
