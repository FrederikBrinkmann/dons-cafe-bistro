"""Explicit, independent XRechnung export; order estimates are not invoice data."""
import base64
import hashlib
import re
import subprocess
import tempfile
from collections import defaultdict
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from xml.etree import ElementTree as ET

from flask import current_app

UBL = "urn:oasis:names:specification:ubl:schema:xsd:Invoice-2"
CBC = "urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2"
CAC = "urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2"
ET.register_namespace("", UBL)
ET.register_namespace("cbc", CBC)
ET.register_namespace("cac", CAC)
CENT = Decimal("0.01")


class InvoiceValidationError(Exception):
    def __init__(self, errors):
        self.errors = errors
        super().__init__("Die Rechnungsangaben sind unvollständig oder ungültig.")


class ValidatorUnavailable(Exception):
    pass


def _element(parent, ns, name, value=None, **attributes):
    child = ET.SubElement(parent, f"{{{ns}}}{name}", attributes)
    if value is not None:
        child.text = str(value)
    return child


def _money(value):
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def _fmt(value):
    return format(value, "f")


def build_invoice(data, require_review=True):
    """Validate all inputs and build a limited EUR/standard VAT UBL invoice."""
    if not isinstance(data, dict):
        raise InvoiceValidationError({"form": "Bitte ein Rechnungsformular übermitteln."})
    errors = {}
    if require_review and data.get("reviewed") is not True:
        errors["reviewed"] = "Bitte die geprüften Rechnungsdaten und die Freigabe bestätigen."

    def text(key, label, maximum=200):
        value = data.get(key)
        if not isinstance(value, str) or not value.strip() or len(value.strip()) > maximum:
            errors[key] = f"{label} ist erforderlich (maximal {maximum} Zeichen)."
            return ""
        value = value.strip()
        if any(ord(c) < 32 for c in value) or any(ord(c) in (0xFFFE, 0xFFFF) for c in value):
            errors[key] = f"{label} enthält ungültige Zeichen."
        return value

    fields = {
        key: text(key, label)
        for key, label in (
            ("invoice_id", "Rechnungsnummer"), ("issue_date", "Rechnungsdatum"),
            ("due_date", "Fälligkeitsdatum"), ("delivery_date", "Leistungsdatum"),
            ("buyer_reference", "Käuferreferenz"),
            ("seller_name", "Name des Verkäufers"), ("seller_street", "Straße des Verkäufers"),
            ("seller_city", "Ort des Verkäufers"), ("seller_postcode", "PLZ des Verkäufers"),
            ("seller_email", "Elektronische Adresse des Verkäufers"),
            ("seller_contact", "Kontaktname"), ("seller_phone", "Kontakttelefon"),
            ("seller_tax_id", "Umsatzsteuer-ID oder Steuernummer"),
            ("buyer_name", "Name des Käufers"), ("buyer_street", "Straße des Käufers"),
            ("buyer_city", "Ort des Käufers"), ("buyer_postcode", "PLZ des Käufers"),
            ("buyer_email", "Elektronische Adresse des Käufers"),
            ("iban", "IBAN"),
        )
    }
    for key in ("issue_date", "due_date", "delivery_date"):
        try:
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", fields[key]):
                raise ValueError
            date.fromisoformat(fields[key])
        except ValueError:
            errors[key] = "Bitte ein gültiges Datum angeben."
    if not any(k in errors for k in ("issue_date", "due_date")) and fields["due_date"] < fields["issue_date"]:
        errors["due_date"] = "Die Fälligkeit darf nicht vor dem Rechnungsdatum liegen."
    for key in ("seller_email", "buyer_email"):
        if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", fields[key]):
            errors[key] = "Bitte eine gültige E-Mail-Adresse angeben."
    for key in ("seller_postcode", "buyer_postcode"):
        if not re.fullmatch(r"\d{5}", fields[key]):
            errors[key] = "Bitte eine fünfstellige deutsche PLZ angeben."
    tax_id_type = data.get("seller_tax_id_type")
    if tax_id_type not in ("VAT", "FC"):
        errors["seller_tax_id_type"] = "Bitte die Art der Steuerkennung auswählen."
    seller_id = text("seller_id", "Verkäuferkennung") if tax_id_type == "FC" else ""
    iban = re.sub(r"\s+", "", fields["iban"]).upper()
    if not re.fullmatch(r"[A-Z]{2}\d{2}[A-Z0-9]{11,30}", iban):
        errors["iban"] = "Bitte eine gültige IBAN angeben."
    else:
        rearranged = iban[4:] + iban[:4]
        digits = "".join(str(ord(c) - 55) if c.isalpha() else c for c in rearranged)
        if int(digits) % 97 != 1:
            errors["iban"] = "Die Prüfziffer der IBAN ist ungültig."

    def number(value, key, label, places, positive=False):
        if not isinstance(value, str) or not re.fullmatch(rf"\d{{1,9}}(?:\.\d{{1,{places}}})?", value):
            errors[key] = f"{label}: Zahl mit höchstens {places} Nachkommastellen eingeben (Punkt als Trennzeichen)."
            return Decimal(0)
        try:
            result = Decimal(value)
        except InvalidOperation:
            errors[key] = f"{label} ist ungültig."
            return Decimal(0)
        if positive and result <= 0:
            errors[key] = f"{label} muss größer als null sein."
        return result

    raw_lines = data.get("lines")
    lines = []
    if not isinstance(raw_lines, list) or not 1 <= len(raw_lines) <= 30:
        errors["lines"] = "Bitte zwischen einer und 30 Positionen angeben."
    else:
        for index, raw in enumerate(raw_lines):
            prefix = f"lines.{index}"
            if not isinstance(raw, dict):
                errors[prefix] = "Ungültige Position."
                continue
            name = raw.get("name")
            if not isinstance(name, str) or not name.strip() or len(name.strip()) > 200 or any(ord(c) < 32 or ord(c) in (0xFFFE, 0xFFFF) for c in name):
                errors[f"{prefix}.name"] = "Bitte eine gültige Bezeichnung eingeben."
                name = ""
            qty = number(raw.get("quantity"), f"{prefix}.quantity", "Menge", 3, True)
            price = number(raw.get("price"), f"{prefix}.price", "Nettopreis", 2)
            rate = number(raw.get("rate"), f"{prefix}.rate", "Umsatzsteuersatz", 2, True)
            if rate > 100:
                errors[f"{prefix}.rate"] = "Der Steuersatz darf 100 % nicht überschreiten."
            lines.append((name.strip(), qty, price, rate, _money(qty * price)))
    if errors:
        raise InvoiceValidationError(errors)

    root = ET.Element(f"{{{UBL}}}Invoice")
    def basic(parent, name, value, **attrs):
        return _element(parent, CBC, name, value, **attrs)
    def aggregate(parent, name):
        return _element(parent, CAC, name)
    basic(root, "CustomizationID", "urn:cen.eu:en16931:2017#compliant#urn:xeinkauf.de:kosit:xrechnung_3.0")
    basic(root, "ProfileID", "urn:fdc:peppol.eu:2017:poacc:billing:01:1.0")
    basic(root, "ID", fields["invoice_id"])
    basic(root, "IssueDate", fields["issue_date"])
    basic(root, "DueDate", fields["due_date"])
    basic(root, "InvoiceTypeCode", "380")
    basic(root, "DocumentCurrencyCode", "EUR")
    basic(root, "BuyerReference", fields["buyer_reference"])
    for role in ("seller", "buyer"):
        party = aggregate(aggregate(root, "AccountingSupplierParty" if role == "seller" else "AccountingCustomerParty"), "Party")
        basic(party, "EndpointID", fields[f"{role}_email"], schemeID="EM")
        if role == "seller" and seller_id:
            basic(aggregate(party, "PartyIdentification"), "ID", seller_id)
        address = aggregate(party, "PostalAddress")
        basic(address, "StreetName", fields[f"{role}_street"])
        basic(address, "CityName", fields[f"{role}_city"])
        basic(address, "PostalZone", fields[f"{role}_postcode"])
        basic(aggregate(address, "Country"), "IdentificationCode", "DE")
        if role == "seller":
            tax = aggregate(party, "PartyTaxScheme")
            basic(tax, "CompanyID", fields["seller_tax_id"])
            basic(aggregate(tax, "TaxScheme"), "ID", tax_id_type)
        legal = aggregate(party, "PartyLegalEntity")
        basic(legal, "RegistrationName", fields[f"{role}_name"])
        if role == "seller":
            contact = aggregate(party, "Contact")
            basic(contact, "Name", fields["seller_contact"])
            basic(contact, "Telephone", fields["seller_phone"])
            basic(contact, "ElectronicMail", fields["seller_email"])
    delivery = aggregate(root, "Delivery")
    basic(delivery, "ActualDeliveryDate", fields["delivery_date"])
    payment = aggregate(root, "PaymentMeans")
    basic(payment, "PaymentMeansCode", "30")
    basic(aggregate(payment, "PayeeFinancialAccount"), "ID", iban)
    rates = defaultdict(Decimal)
    for _, _, _, rate, amount in lines:
        rates[rate] += amount
    taxes = {rate: _money(amount * rate / 100) for rate, amount in rates.items()}
    total_net = sum(rates.values(), Decimal(0))
    total_tax = sum(taxes.values(), Decimal(0))
    if require_review and data.get("reviewed_total") != _fmt(total_net + total_tax):
        raise InvoiceValidationError({"reviewed_total": "Bitte die aktuellen Summen erneut prüfen und bestätigen."})
    tax_total = aggregate(root, "TaxTotal")
    basic(tax_total, "TaxAmount", _fmt(total_tax), currencyID="EUR")
    for rate, amount in sorted(rates.items()):
        sub = aggregate(tax_total, "TaxSubtotal")
        basic(sub, "TaxableAmount", _fmt(amount), currencyID="EUR")
        basic(sub, "TaxAmount", _fmt(taxes[rate]), currencyID="EUR")
        category = aggregate(sub, "TaxCategory")
        basic(category, "ID", "S")
        basic(category, "Percent", _fmt(rate))
        basic(aggregate(category, "TaxScheme"), "ID", "VAT")
    totals = aggregate(root, "LegalMonetaryTotal")
    for name, value in (("LineExtensionAmount", total_net), ("TaxExclusiveAmount", total_net),
                        ("TaxInclusiveAmount", total_net + total_tax), ("PayableAmount", total_net + total_tax)):
        basic(totals, name, _fmt(value), currencyID="EUR")
    for index, (name, qty, price, rate, amount) in enumerate(lines, 1):
        line = aggregate(root, "InvoiceLine")
        basic(line, "ID", index)
        basic(line, "InvoicedQuantity", _fmt(qty), unitCode="C62")
        basic(line, "LineExtensionAmount", _fmt(amount), currencyID="EUR")
        item = aggregate(line, "Item")
        basic(item, "Name", name)
        category = aggregate(item, "ClassifiedTaxCategory")
        basic(category, "ID", "S")
        basic(category, "Percent", _fmt(rate))
        basic(aggregate(category, "TaxScheme"), "ID", "VAT")
        basic(aggregate(line, "Price"), "PriceAmount", _fmt(price), currencyID="EUR")
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def validate_official(xml):
    """Fail closed unless the locally configured KoSIT process accepts the XML."""
    jar = current_app.config.get("XRECHNUNG_VALIDATOR_JAR", "")
    scenarios = current_app.config.get("XRECHNUNG_SCENARIOS", "")
    if not jar or not scenarios or not Path(jar).is_file() or not Path(scenarios).is_file():
        raise ValidatorUnavailable("Der lokale KoSIT-Validator ist nicht eingerichtet.")
    try:
        with tempfile.TemporaryDirectory(prefix="dons-xrechnung-") as directory:
            source = Path(directory) / "invoice.xml"
            source.write_bytes(xml)
            result = subprocess.run(
                ["java", "-jar", jar, "-s", scenarios, "-r", str(Path(scenarios).parent),
                 "-o", directory, str(source)],
                capture_output=True, timeout=60, check=False,
            )
            if result.returncode != 0:
                report_path = Path(directory) / "invoice-report.xml"
                if report_path.is_file():
                    rejected = ET.parse(report_path).getroot()
                    rep = "{http://www.xoev.de/de/validator/varl/1}"
                    messages = [
                        " ".join((message.text or "").split())[:300]
                        for message in rejected.iter(rep + "message")
                        if message.get("level") == "error" and message.text
                    ][:5]
                    if messages:
                        raise ValidatorUnavailable("KoSIT hat die Rechnung abgelehnt: " + " | ".join(messages))
                raise ValidatorUnavailable("KoSIT hat die Rechnung nicht akzeptiert oder konnte sie nicht prüfen. Export abgebrochen.")
            report = ET.parse(Path(directory) / "invoice-report.xml").getroot()
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValidatorUnavailable("Der lokale KoSIT-Validator konnte nicht ausgeführt werden.") from exc
    except ET.ParseError as exc:
        raise ValidatorUnavailable("Der KoSIT-Prüfbericht ist ungültig. Export abgebrochen.") from exc
    rep = "{http://www.xoev.de/de/validator/varl/1}"
    scenario = "{http://www.xoev.de/de/validator/framework/1/scenarios}"
    expected_hash = base64.b64encode(hashlib.sha256(xml).digest()).decode("ascii")
    if (
        report.tag != rep + "report"
        or report.get("valid") != "true"
        or not (report.findtext(f"{rep}engine/{rep}name") or "").startswith("KoSIT Validator ")
        or report.findtext(f"{rep}documentIdentification/{rep}documentHash/{rep}hashAlgorithm") != "SHA-256"
        or report.findtext(f"{rep}documentIdentification/{rep}documentHash/{rep}hashValue") != expected_hash
        or report.findtext(f"{rep}scenarioMatched/{scenario}scenario/{scenario}name") != "EN16931 XRechnung (UBL Invoice)"
        or report.find(f"{rep}assessment/{rep}accept") is None
    ):
        raise ValidatorUnavailable("KoSIT hat die XRechnung nicht eindeutig akzeptiert. Export abgebrochen.")
