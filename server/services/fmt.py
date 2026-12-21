"""Deutsche Zahlen- und Datumsformate für Rechnung, E-Mails und Matrix-Nachrichten.

Eine Stelle, damit Rechnung und Mails zur selben Bestellung dieselbe Schreibweise
zeigen („2.523,50 €“, „03.02.2027“)."""
from datetime import date
from decimal import Decimal

NBSP = " "


def amount(value) -> str:
    """1234.5 -> "1.234,50" """
    text = f"{Decimal(str(value)):,.2f}"
    return text.replace(",", "X").replace(".", ",").replace("X", ".")


def euro(value, nbsp: bool = False) -> str:
    """1234.5 -> "1.234,50 €" (in der PDF mit geschütztem Leerzeichen)."""
    return f"{amount(value)}{NBSP if nbsp else ' '}€"


def date_de(value) -> str:
    """date(2027, 2, 3) oder "2027-02-03" -> "03.02.2027"; Unlesbares bleibt unverändert."""
    if isinstance(value, str):
        try:
            value = date.fromisoformat(value)
        except ValueError:
            return value
    return value.strftime("%d.%m.%Y")
