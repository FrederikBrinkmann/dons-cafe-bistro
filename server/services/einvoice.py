"""Rechnungsdaten (§ 14 UStG) und E-Rechnung im Format XRechnung 3.0 (UN/CEFACT CII).

Eine Stelle rechnet Netto, Umsatzsteuer und Brutto je Steuersatz aus; die PDF-Rechnung
(services/invoice.py) und die XRechnung verwenden dieselben Zahlen. Keine
Flask-Request-Abhängigkeit: Einstellungen kommen über `seller_settings()` aus der
App-Konfiguration, damit auch matrix_worker.py die Rechnung erzeugen kann.

Grenzen (bewusst): nur Euro, nur Steuerkategorie S (7 %/19 %), keine Rabatte.
Eine Stornorechnung (TypeCode 381, Verweis auf die Originalrechnung) entsteht nur aus
der archivierten Originalrechnung (`storno_data`), nie neu aus der Bestellung. Die steuerliche Zuordnung (Satz je Art „speisen“/„getraenke“,
Ausnahmen je Produkt, Lieferpauschale) steht in data/business.yaml.
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass, field, fields
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from zoneinfo import ZoneInfo

CENT = Decimal("0.01")
LOCAL_TZ = ZoneInfo("Europe/Berlin")
DELIVERY_NAME = "Lieferpauschale"

NS = {
    "rsm": "urn:un:unece:uncefact:data:standard:CrossIndustryInvoice:100",
    "ram": "urn:un:unece:uncefact:data:standard:ReusableAggregateBusinessInformationEntity:100",
    "udt": "urn:un:unece:uncefact:data:standard:UnqualifiedDataType:100",
    "qdt": "urn:un:unece:uncefact:data:standard:QualifiedDataType:100",
}
for _prefix, _uri in NS.items():
    ET.register_namespace(_prefix, _uri)

ALLOWED_RATES = {Decimal("7"), Decimal("19")}
VAT_ID = re.compile(r"DE[0-9]{9}")
# Steuernummer: 10 bis 13 Ziffern, Schrägstriche/Leerzeichen erlaubt (z. B. "19 123 45678").
TAX_NUMBER = re.compile(r"[0-9][0-9 /]{8,16}[0-9]")
EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")
POSTCODE_DE = re.compile(r"[0-9]{5}")


class InvoiceDataError(Exception):
    """Für diese Bestellung kann keine (vollständige) Rechnung erstellt werden."""


def percent(rate) -> str:
    """Decimal("19.00") -> "19", Decimal("7.5") -> "7.5" """
    return f"{Decimal(str(rate)):.2f}".rstrip("0").rstrip(".")


def money(value) -> Decimal:
    return Decimal(str(value)).quantize(CENT, rounding=ROUND_HALF_UP)


def _iban_ok(iban: str) -> bool:
    if not re.fullmatch(r"[A-Z]{2}[0-9]{2}[A-Z0-9]{11,30}", iban):
        return False
    digits = "".join(str(int(c, 36)) for c in iban[4:] + iban[:4])
    return int(digits) % 97 == 1


@dataclass
class Seller:
    name: str
    owner: str
    street: str
    postcode: str
    city: str
    country: str
    email: str
    phone: str
    vat_id: str = ""
    tax_number: str = ""
    iban: str = ""
    bic: str = ""
    bank: str = ""
    payment_days: int = 14
    account_holder: str = ""  # Name, unter dem das Konto bei der Bank geführt wird

    @property
    def payee_name(self) -> str:
        """Kontoinhaber für Überweisungen; muss zur Bank passen (Empfängerüberprüfung)."""
        return self.account_holder or self.name

    def has_tax_id(self) -> bool:
        """§ 14 Abs. 4 Nr. 2 UStG: Steuernummer oder USt-IdNr. auf jeder Rechnung."""
        return bool((self.vat_id and VAT_ID.fullmatch(self.vat_id))
                    or (self.tax_number and TAX_NUMBER.fullmatch(self.tax_number)))

    def problems(self) -> list[str]:
        """Was für eine XRechnung fehlt oder offensichtlich falsch ist."""
        found = []
        for key, label in (("name", "Name"), ("street", "Straße"), ("postcode", "PLZ"), ("city", "Ort"),
                           ("phone", "Telefon"), ("owner", "Ansprechpartner")):
            if not getattr(self, key).strip():
                found.append(f"Verkäufer: {label} fehlt")
        if not EMAIL.fullmatch(self.email or ""):
            found.append("Verkäufer: E-Mail fehlt oder ist ungültig (SELLER_EMAIL/SMTP_FROM)")
        if self.vat_id and not VAT_ID.fullmatch(self.vat_id):
            found.append("SELLER_VAT_ID ist keine deutsche USt-IdNr. (DE + 9 Ziffern)")
        if self.tax_number and not TAX_NUMBER.fullmatch(self.tax_number):
            found.append("SELLER_TAX_NUMBER ist keine Steuernummer (10 bis 13 Ziffern)")
        if not self.has_tax_id():
            found.append("Verkäufer: USt-IdNr. (SELLER_VAT_ID) oder Steuernummer (SELLER_TAX_NUMBER) fehlt")
        if self.iban and not _iban_ok(self.iban):
            found.append("SELLER_IBAN ist ungültig")
        return found


@dataclass
class Buyer:
    name: str
    street: str
    postcode: str
    city: str
    country: str
    email: str
    contact: str = ""
    reference: str = ""


@dataclass
class Line:
    name: str
    quantity: int
    rate: Decimal
    net_unit: Decimal       # Netto-Einzelpreis (bis 4 Nachkommastellen)
    net: Decimal            # Netto-Positionsbetrag
    gross: Decimal          # Brutto-Positionsbetrag (nur Anzeige)


@dataclass
class InvoiceData:
    number: str
    issue_date: date
    delivery_date: date
    seller: Seller
    buyer: Buyer | None
    lines: list[Line]
    prices_include_vat: bool
    bases: dict = field(default_factory=dict)   # Satz -> Netto
    taxes: dict = field(default_factory=dict)   # Satz -> USt.
    bank_transfer: bool = False
    type_code: str = "380"                      # 380 Rechnung, 381 Stornorechnung
    original_number: str = ""                   # nur Storno: storniert diese Rechnung
    original_date: date | None = None

    @property
    def is_storno(self) -> bool:
        return self.type_code == "381"

    @property
    def net_total(self) -> Decimal:
        return sum(self.bases.values(), Decimal(0))

    @property
    def tax_total(self) -> Decimal:
        return sum(self.taxes.values(), Decimal(0))

    @property
    def gross_total(self) -> Decimal:
        return self.net_total + self.tax_total

    @property
    def due_date(self) -> date:
        return self.issue_date + timedelta(days=self.seller.payment_days)

    @property
    def payment_terms(self) -> str:
        if self.is_storno:
            return (f"Storno der Rechnung {self.original_number}. Bereits gezahlte Beträge werden "
                    "erstattet.")
        if self.bank_transfer:
            return f"Zahlbar innerhalb von {self.seller.payment_days} Tagen nach Rechnungserhalt ohne Abzug."
        return "Zahlung erfolgt bei Abholung bzw. Lieferung."


def _rate(value) -> Decimal:
    rate = Decimal(str(value))
    if rate not in ALLOWED_RATES:
        raise InvoiceDataError(f"Steuersatz {value} % wird nicht unterstützt (nur 7 % oder 19 %).")
    return rate


def rate_for(name: str, vat_rates: dict, kind: str | None = None) -> Decimal:
    """Steuersatz einer Position: Ausnahme je Produktname (items), sonst der Satz der Art
    („speisen“/„getraenke“), sonst default."""
    vat_rates = vat_rates or {}
    items = vat_rates.get("items") or {}
    if name in items:
        return _rate(items[name])
    if kind and vat_rates.get(kind) is not None:
        return _rate(vat_rates[kind])
    return _rate(vat_rates.get("default", "7"))


def delivery_lines(fee, goods: list[tuple[Decimal, Decimal]], setting) -> list[tuple]:
    """Lieferpauschale als Rechnungsposition(en).

    setting "7"/"19": fester Satz. setting "anteilig": Die Pauschale ist Nebenleistung
    und wird im Verhältnis der Warenwerte auf die Steuersätze verteilt (bei reinen
    Speisebestellungen also eine Position zu 7 %). goods: [(Brutto- bzw. Nettobetrag, Satz)].
    """
    fee = money(fee)
    if str(setting).strip().lower() != "anteilig":
        return [(DELIVERY_NAME, 1, fee, _rate(setting))]
    by_rate: dict[Decimal, Decimal] = {}
    for amount, rate in goods:
        by_rate[rate] = by_rate.get(rate, Decimal(0)) + amount
    total = sum(by_rate.values(), Decimal(0))
    if len(by_rate) <= 1 or total <= 0:
        rate = next(iter(by_rate), Decimal(7))
        return [(DELIVERY_NAME, 1, fee, rate)]
    shares = {rate: money(fee * amount / total) for rate, amount in sorted(by_rate.items())}
    largest = max(shares, key=lambda rate: (by_rate[rate], rate))
    shares[largest] += fee - sum(shares.values(), Decimal(0))
    return [(f"{DELIVERY_NAME} (Anteil {percent(rate)} %)", 1, share, rate)
            for rate, share in shares.items() if share > 0]


def local_date(value: datetime | None) -> date:
    """Datum in Kiel für einen in UTC (ohne Zeitzone) gespeicherten Zeitpunkt."""
    value = value or datetime.utcnow()
    if value.tzinfo is None:
        value = value.replace(tzinfo=ZoneInfo("UTC"))
    return value.astimezone(LOCAL_TZ).date()


def compute_lines(raw_lines, prices_include_vat: bool):
    """raw_lines: [(name, qty, unit_price, rate)]. Gibt (lines, bases, taxes) zurück.

    Nettopreise: USt. = Netto je Satz × Satz.
    Bruttopreise (Endkundenpreise auf der Website): Der Brutto-Endbetrag bleibt exakt
    der bestellte Betrag; die USt. je Satz wird herausgerechnet, die Netto-Positionen
    werden so verteilt, dass ihre Summe genau die Netto-Bemessungsgrundlage ergibt.
    """
    lines: list[Line] = []
    for name, qty, unit, rate in raw_lines:
        unit = money(unit)
        if qty <= 0 or unit <= 0:
            raise InvoiceDataError(f"Position „{name}“ hat keine gültige Menge oder keinen Preis.")
        amount = (unit * qty).quantize(CENT)
        if prices_include_vat:
            net_unit = (unit * 100 / (100 + rate)).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
            net = (amount * 100 / (100 + rate)).quantize(CENT, rounding=ROUND_HALF_UP)
            lines.append(Line(name, qty, rate, net_unit, net, amount))
        else:
            gross = (amount * (100 + rate) / 100).quantize(CENT, rounding=ROUND_HALF_UP)
            lines.append(Line(name, qty, rate, unit, amount, gross))

    bases, taxes = {}, {}
    for rate in sorted({line.rate for line in lines}):
        group = [line for line in lines if line.rate == rate]
        if prices_include_vat:
            gross = sum((line.gross for line in group), Decimal(0))
            tax = (gross * rate / (100 + rate)).quantize(CENT, rounding=ROUND_HALF_UP)
            base = gross - tax
            # Rundungsrest der Positionen auf die größte Position dieses Satzes legen.
            rest = base - sum((line.net for line in group), Decimal(0))
            if rest:
                max(group, key=lambda line: line.net).net += rest
        else:
            base = sum((line.net for line in group), Decimal(0))
            tax = (base * rate / 100).quantize(CENT, rounding=ROUND_HALF_UP)
        bases[rate], taxes[rate] = base, tax
    return lines, bases, taxes


def _clean_tax_number(value: str) -> str:
    return " ".join((value or "").split())


def seller_settings(config: dict, business: dict) -> Seller:
    inv = business.get("invoice") or {}
    return Seller(
        name=str(config.get("SELLER_LEGAL_NAME") or inv.get("legal_name") or business.get("name") or ""),
        owner=str(inv.get("owner") or ""),
        street=str(inv.get("street") or ""),
        postcode=str(inv.get("postcode") or ""),
        city=str(inv.get("city") or ""),
        country=str(inv.get("country") or "DE"),
        email=str(config.get("SELLER_EMAIL") or config.get("SMTP_FROM") or ""),
        phone=str(config.get("SELLER_PHONE") or business.get("phone") or ""),
        vat_id=(config.get("SELLER_VAT_ID") or "").replace(" ", "").upper(),
        tax_number=_clean_tax_number(config.get("SELLER_TAX_NUMBER") or ""),
        iban=(config.get("SELLER_IBAN") or "").replace(" ", "").upper(),
        bic=(config.get("SELLER_BIC") or "").replace(" ", "").upper(),
        bank=str(config.get("SELLER_BANK") or ""),
        payment_days=int(inv.get("payment_days") or 14),
        account_holder=" ".join(str(config.get("SELLER_ACCOUNT_HOLDER") or inv.get("account_holder") or "").split()),
    )


def order_buyer(order) -> Buyer | None:
    """Rechnungsempfänger für eine E-Rechnung: nur mit Firma und vollständiger Anschrift."""
    company = (getattr(order, "company", None) or "").strip()
    street = (getattr(order, "billing_street", None) or "").strip()
    postcode = (getattr(order, "billing_postcode", None) or "").strip()
    city = (getattr(order, "billing_city", None) or "").strip()
    if not (company and street and postcode and city):
        return None
    return Buyer(
        name=company, street=street, postcode=postcode, city=city, country="DE",
        email=order.email, contact=order.customer_name,
        reference=(getattr(order, "buyer_reference", None) or "").strip() or f"Bestellung {order.id}",
    )


def invoice_number(order) -> str:
    return f"RE-{order.id:05d}"


def order_invoice_data(order, config: dict, business: dict, kinds: dict | None = None,
                       invoice_names: dict | None = None) -> InvoiceData:
    """kinds/invoice_names: Name -> Art bzw. Rechnungsbezeichnung aus dem aktuellen
    Bestellformular, für ältere Bestellungen, in denen sie noch nicht gespeichert sind.
    Der Steuersatz richtet sich nach dem Bestellnamen (Ausnahmen in business.yaml)."""
    inv = business.get("invoice") or {}
    vat_rates = inv.get("vat_rates") or {}
    prices_include_vat = bool(inv.get("prices_include_vat", True))
    raw = []
    for item in order.items():
        if item.get("unit_price") is None:
            raise InvoiceDataError(f"Position „{item['name']}“ hat noch keinen Preis (auf Anfrage).")
        kind = item.get("kind") or (kinds or {}).get(item["name"])
        billed = item.get("invoice_name") or (invoice_names or {}).get(item["name"]) or item["name"]
        raw.append((billed, int(item["qty"]), item["unit_price"], rate_for(item["name"], vat_rates, kind)))
    if order.delivery_fee:
        goods = [(money(unit) * qty, rate) for _, qty, unit, rate in raw]
        raw.extend(delivery_lines(order.delivery_fee, goods, vat_rates.get("delivery", "7")))
    lines, bases, taxes = compute_lines(raw, prices_include_vat)
    issued = local_date(order.confirmed_at or order.created_at)
    buyer = order_buyer(order)
    seller = seller_settings(config, business)
    return InvoiceData(
        number=invoice_number(order), issue_date=issued,
        delivery_date=datetime.strptime(order.pickup_date, "%Y-%m-%d").date(),
        seller=seller, buyer=buyer, lines=lines, prices_include_vat=prices_include_vat,
        bases=bases, taxes=taxes, bank_transfer=bool(buyer and seller.iban),
    )


def storno_number(order) -> str:
    return f"ST-{order.id:05d}"


def storno_data(original: InvoiceData, number: str, issue_date: date) -> InvoiceData:
    """Stornorechnung zur archivierten Originalrechnung: dieselben Positionen, Sätze und
    Beträge, Verkäufer- und Käuferangaben wie damals; nur Nummer, Datum und Art neu.
    Die Beträge bleiben positiv (TypeCode 381); die PDF zeigt sie mit Minuszeichen."""
    return InvoiceData(
        number=number, issue_date=issue_date, delivery_date=original.delivery_date,
        seller=original.seller, buyer=original.buyer, lines=original.lines,
        prices_include_vat=original.prices_include_vat, bases=dict(original.bases), taxes=dict(original.taxes),
        bank_transfer=False, type_code="381", original_number=original.number,
        original_date=original.issue_date,
    )


# --- Archiv-Abbild ----------------------------------------------------------------
# Die Rechnung wird beim Ausstellen eingefroren (services/archive.py): Beträge, Sätze,
# Verkäufer- und Bankdaten so, wie sie auf der verschickten Rechnung stehen.

def snapshot(data: InvoiceData) -> dict:
    def plain(value):
        if isinstance(value, dict):
            return {str(key): plain(item) for key, item in value.items()}
        if isinstance(value, list):
            return [plain(item) for item in value]
        if isinstance(value, (Decimal, date)):
            return str(value)
        return value
    return plain(asdict(data))


def from_snapshot(values: dict) -> InvoiceData:
    def build(cls, raw):
        known = {f.name for f in fields(cls)}
        return cls(**{key: value for key, value in raw.items() if key in known})
    lines = [Line(**{**line, "rate": Decimal(line["rate"]), "net_unit": Decimal(line["net_unit"]),
                     "net": Decimal(line["net"]), "gross": Decimal(line["gross"])}) for line in values["lines"]]
    original_date = values.get("original_date")
    return InvoiceData(
        number=values["number"], issue_date=date.fromisoformat(values["issue_date"]),
        delivery_date=date.fromisoformat(values["delivery_date"]), seller=build(Seller, values["seller"]),
        buyer=build(Buyer, values["buyer"]) if values.get("buyer") else None, lines=lines,
        prices_include_vat=values["prices_include_vat"],
        bases={Decimal(k): Decimal(v) for k, v in values["bases"].items()},
        taxes={Decimal(k): Decimal(v) for k, v in values["taxes"].items()},
        bank_transfer=values.get("bank_transfer", False), type_code=values.get("type_code", "380"),
        original_number=values.get("original_number", ""),
        original_date=date.fromisoformat(original_date) if original_date else None,
    )


def xrechnung_problems(data: InvoiceData) -> list[str]:
    found = list(data.seller.problems())
    if data.buyer is None:
        found.append("Käufer: Firma und Rechnungsanschrift fehlen (nur für Geschäftskunden)")
    else:
        if not EMAIL.fullmatch(data.buyer.email or ""):
            found.append("Käufer: E-Mail ungültig")
        if data.buyer.country == "DE" and not POSTCODE_DE.fullmatch(data.buyer.postcode):
            found.append("Käufer: PLZ muss fünfstellig sein")
    if not data.seller.iban and not data.is_storno:
        found.append("SELLER_IBAN fehlt (Zahlung per Überweisung)")
    if data.is_storno and not data.original_number:
        found.append("Storno ohne Originalrechnung")
    return found


# --- CII-XML -----------------------------------------------------------------

def _el(parent, name, text=None, **attributes):
    prefix, local = name.split(":")
    node = ET.SubElement(parent, f"{{{NS[prefix]}}}{local}", {k: str(v) for k, v in attributes.items()})
    if text is not None:
        node.text = str(text)
    return node


def _date(parent, name, value: date):
    node = _el(parent, name)
    _el(node, "udt:DateTimeString", value.strftime("%Y%m%d"), format="102")


def _address(parent, street, postcode, city, country):
    address = _el(parent, "ram:PostalTradeAddress")
    _el(address, "ram:PostcodeCode", postcode)
    _el(address, "ram:LineOne", street)
    _el(address, "ram:CityName", city)
    _el(address, "ram:CountryID", country)


def _rate_text(rate: Decimal) -> str:
    return f"{rate:.2f}"


def xrechnung_xml(data: InvoiceData) -> bytes:
    """XRechnung 3.0 (CII). Wirft InvoiceDataError, wenn Pflichtangaben fehlen."""
    problems = xrechnung_problems(data)
    if problems:
        raise InvoiceDataError("; ".join(problems))
    seller, buyer = data.seller, data.buyer

    root = ET.Element(f"{{{NS['rsm']}}}CrossIndustryInvoice")
    context = _el(root, "rsm:ExchangedDocumentContext")
    _el(_el(context, "ram:BusinessProcessSpecifiedDocumentContextParameter"), "ram:ID",
        "urn:fdc:peppol.eu:2017:poacc:billing:01:1.0")
    _el(_el(context, "ram:GuidelineSpecifiedDocumentContextParameter"), "ram:ID",
        "urn:cen.eu:en16931:2017#compliant#urn:xeinkauf.de:kosit:xrechnung_3.0")

    doc = _el(root, "rsm:ExchangedDocument")
    _el(doc, "ram:ID", data.number)
    _el(doc, "ram:TypeCode", data.type_code)
    _date(doc, "ram:IssueDateTime", data.issue_date)
    if seller.owner:
        _el(_el(doc, "ram:IncludedNote"), "ram:Content", f"Inhaber: {seller.owner}")
    if data.is_storno:
        when = f" vom {data.original_date:%d.%m.%Y}" if data.original_date else ""
        _el(_el(doc, "ram:IncludedNote"), "ram:Content", f"Stornorechnung zu Rechnung {data.original_number}{when}")

    transaction = _el(root, "rsm:SupplyChainTradeTransaction")
    for index, line in enumerate(data.lines, 1):
        item = _el(transaction, "ram:IncludedSupplyChainTradeLineItem")
        _el(_el(item, "ram:AssociatedDocumentLineDocument"), "ram:LineID", index)
        _el(_el(item, "ram:SpecifiedTradeProduct"), "ram:Name", line.name)
        agreement = _el(item, "ram:SpecifiedLineTradeAgreement")
        _el(_el(agreement, "ram:NetPriceProductTradePrice"), "ram:ChargeAmount", line.net_unit)
        _el(_el(item, "ram:SpecifiedLineTradeDelivery"), "ram:BilledQuantity", line.quantity, unitCode="H87")
        settlement = _el(item, "ram:SpecifiedLineTradeSettlement")
        tax = _el(settlement, "ram:ApplicableTradeTax")
        _el(tax, "ram:TypeCode", "VAT")
        _el(tax, "ram:CategoryCode", "S")
        _el(tax, "ram:RateApplicablePercent", _rate_text(line.rate))
        _el(_el(settlement, "ram:SpecifiedTradeSettlementLineMonetarySummation"), "ram:LineTotalAmount",
            f"{line.net:.2f}")

    agreement = _el(transaction, "ram:ApplicableHeaderTradeAgreement")
    _el(agreement, "ram:BuyerReference", buyer.reference)
    party = _el(agreement, "ram:SellerTradeParty")
    if not seller.vat_id:
        # BR-CO-26: ohne USt-IdNr. braucht der Verkäufer eine Kennung (BT-29).
        _el(party, "ram:ID", seller.tax_number)
    _el(party, "ram:Name", seller.name)
    contact = _el(party, "ram:DefinedTradeContact")
    _el(contact, "ram:PersonName", seller.owner)
    _el(_el(contact, "ram:TelephoneUniversalCommunication"), "ram:CompleteNumber", seller.phone)
    _el(_el(contact, "ram:EmailURIUniversalCommunication"), "ram:URIID", seller.email)
    _address(party, seller.street, seller.postcode, seller.city, seller.country)
    _el(_el(party, "ram:URIUniversalCommunication"), "ram:URIID", seller.email, schemeID="EM")
    if seller.tax_number:
        _el(_el(party, "ram:SpecifiedTaxRegistration"), "ram:ID", seller.tax_number, schemeID="FC")
    if seller.vat_id:
        _el(_el(party, "ram:SpecifiedTaxRegistration"), "ram:ID", seller.vat_id, schemeID="VA")
    party = _el(agreement, "ram:BuyerTradeParty")
    _el(party, "ram:Name", buyer.name)
    if buyer.contact:
        _el(_el(party, "ram:DefinedTradeContact"), "ram:PersonName", buyer.contact)
    _address(party, buyer.street, buyer.postcode, buyer.city, buyer.country)
    _el(_el(party, "ram:URIUniversalCommunication"), "ram:URIID", buyer.email, schemeID="EM")

    delivery = _el(transaction, "ram:ApplicableHeaderTradeDelivery")
    _date(_el(delivery, "ram:ActualDeliverySupplyChainEvent"), "ram:OccurrenceDateTime", data.delivery_date)

    settlement = _el(transaction, "ram:ApplicableHeaderTradeSettlement")
    _el(settlement, "ram:InvoiceCurrencyCode", "EUR")
    means = _el(settlement, "ram:SpecifiedTradeSettlementPaymentMeans")
    if data.is_storno:
        _el(means, "ram:TypeCode", "1")  # nicht festgelegt: Erstattung nur, falls schon gezahlt
    else:
        _el(means, "ram:TypeCode", "58")
        account = _el(means, "ram:PayeePartyCreditorFinancialAccount")
        _el(account, "ram:IBANID", seller.iban)
        _el(account, "ram:AccountName", seller.payee_name)
        if seller.bic:
            _el(_el(means, "ram:PayeeSpecifiedCreditorFinancialInstitution"), "ram:BICID", seller.bic)
    for rate in sorted(data.bases):
        tax = _el(settlement, "ram:ApplicableTradeTax")
        _el(tax, "ram:CalculatedAmount", f"{data.taxes[rate]:.2f}")
        _el(tax, "ram:TypeCode", "VAT")
        _el(tax, "ram:BasisAmount", f"{data.bases[rate]:.2f}")
        _el(tax, "ram:CategoryCode", "S")
        _el(tax, "ram:RateApplicablePercent", _rate_text(rate))
    terms = _el(settlement, "ram:SpecifiedTradePaymentTerms")
    _el(terms, "ram:Description", data.payment_terms)
    if not data.is_storno:
        _date(terms, "ram:DueDateDateTime", data.due_date)
    summary = _el(settlement, "ram:SpecifiedTradeSettlementHeaderMonetarySummation")
    _el(summary, "ram:LineTotalAmount", f"{data.net_total:.2f}")
    _el(summary, "ram:TaxBasisTotalAmount", f"{data.net_total:.2f}")
    _el(summary, "ram:TaxTotalAmount", f"{data.tax_total:.2f}", currencyID="EUR")
    _el(summary, "ram:GrandTotalAmount", f"{data.gross_total:.2f}")
    _el(summary, "ram:DuePayableAmount", f"{data.gross_total:.2f}")
    if data.is_storno:
        reference = _el(settlement, "ram:InvoiceReferencedDocument")  # BT-25/BT-26
        _el(reference, "ram:IssuerAssignedID", data.original_number)
        if data.original_date:
            issued = _el(reference, "ram:FormattedIssueDateTime")
            _el(issued, "qdt:DateTimeString", data.original_date.strftime("%Y%m%d"), format="102")
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)
