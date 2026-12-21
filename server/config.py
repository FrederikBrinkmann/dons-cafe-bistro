import os
from pathlib import Path

from dotenv import load_dotenv

# server/config.py -> server/ -> Repo-Root ("Dons Website")
SERVER_DIR = Path(__file__).resolve().parent
SITE_DIR = SERVER_DIR.parent

load_dotenv(SERVER_DIR / ".env")


def _bool(name: str, default: str) -> bool:
    return os.getenv(name, default).strip().lower() in {"1", "true", "yes", "on"}


class Config:
    SECRET_KEY = os.getenv("SECRET_KEY", "dev-secret-change-me")
    SQLALCHEMY_DATABASE_URI = os.getenv(
        "DATABASE_URL", f"sqlite:///{SERVER_DIR / 'instance' / 'orders.db'}"
    )
    SQLALCHEMY_TRACK_MODIFICATIONS = False

    SITE_DIR = SITE_DIR
    SITE_DOMAIN = os.getenv("SITE_DOMAIN", "donscafebistro.de")

    MATRIX_HOMESERVER = os.getenv("MATRIX_HOMESERVER", "https://matrix.org")
    MATRIX_USER_ID = os.getenv("MATRIX_USER_ID", "")  # z. B. "@donscafe-bot:matrix.org"
    MATRIX_PASSWORD = os.getenv("MATRIX_PASSWORD", "")
    MATRIX_DEVICE_ID = os.getenv("MATRIX_DEVICE_ID", "dons-cafe-server")
    MATRIX_ROOM_ID = os.getenv("MATRIX_ROOM_ID", "")  # z. B. "!abcDEF:matrix.org"
    MATRIX_CHEF_USER_ID = os.getenv("MATRIX_CHEF_USER_ID", "")  # z. B. "@chef:matrix.org"

    SMTP_HOST = os.getenv("SMTP_HOST", "smtp.example.com")
    SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))
    SMTP_USER = os.getenv("SMTP_USER", "")
    SMTP_PASSWORD = os.getenv("SMTP_PASSWORD", "")
    SMTP_USE_TLS = _bool("SMTP_USE_TLS", "true")
    SMTP_FROM = os.getenv("SMTP_FROM", "noreply@dons-cafe-bistro.de")

    STORE_NOTIFICATION_EMAIL = os.getenv("STORE_NOTIFICATION_EMAIL", "")
    # Kopie (Bcc) jeder verschickten Rechnung und Stornorechnung für die Buchhaltung;
    # ohne Angabe STORE_NOTIFICATION_EMAIL.
    INVOICE_COPY_EMAIL = os.getenv("INVOICE_COPY_EMAIL", "")
    # Ablage aller ausgestellten Rechnungen (PDF, XML, Daten); im Docker-Volume, mit sichern.
    INVOICE_ARCHIVE_DIR = os.getenv("INVOICE_ARCHIVE_DIR", str(SERVER_DIR / "instance" / "invoices"))

    MIN_ORDER_AMOUNT = float(os.getenv("MIN_ORDER_AMOUNT", "50"))
    DELIVERY_FEE = float(os.getenv("DELIVERY_FEE", "50"))
    # Bestellungen je IP-Adresse und Webprozess innerhalb von 10 Minuten (0 = aus)
    ORDER_RATE_LIMIT = int(os.getenv("ORDER_RATE_LIMIT", "5"))
    LEAD_TIME_HOURS = int(os.getenv("LEAD_TIME_HOURS", "48"))

    # Bestelltermine (services/slots.py). Bestellen geht rund um die Uhr; wählbar sind die
    # Uhrzeiten START bis END (einschließlich) im Raster STEP_MIN. Ohne Angabe der ganze Tag.
    # Ohne Uhrzeit zählt für die Vorlaufzeit die erste Uhrzeit des Tages: Ist sie am ersten
    # Tag schon zu früh, muss eine Uhrzeit gewählt werden.
    ORDER_SLOT_START = os.getenv("ORDER_SLOT_START", "00:00")
    ORDER_SLOT_END = os.getenv("ORDER_SLOT_END", "23:45")
    ORDER_SLOT_STEP_MIN = int(os.getenv("ORDER_SLOT_STEP_MIN", "15"))
    ORDER_TIME_REQUIRED = _bool("ORDER_TIME_REQUIRED", "false")
    ORDER_DAYS_SHOWN = int(os.getenv("ORDER_DAYS_SHOWN", "21"))  # Tage in der Leiste, später per Kalender
    ORDER_MAX_DAYS_AHEAD = int(os.getenv("ORDER_MAX_DAYS_AHEAD", "365"))
    # Zeitraum, in dem Don Bestellungen annimmt oder ablehnt (Ortszeit Kiel). Bestellen geht
    # rund um die Uhr; reagiert Don außerhalb davon mit ✅/❌, wird die Entscheidung vorgemerkt
    # und erst bei Beginn des nächsten Zeitraums ausgeführt und dem Kunden gemailt.
    ORDER_DECISION_START = os.getenv("ORDER_DECISION_START", "08:00")
    ORDER_DECISION_END = os.getenv("ORDER_DECISION_END", "18:00")

    BUSINESS_DATA_FILE = SERVER_DIR / "data" / "business.yaml"

    # Rechnungsangaben (§ 14 UStG, XRechnung). Nur in .env auf dem Server, nicht im Repo.
    # SELLER_VAT_ID: USt-IdNr. (DE + 9 Ziffern) und/oder SELLER_TAX_NUMBER: Steuernummer
    # vom Finanzamt. NICHT die persönliche 11-stellige Steuer-Identifikationsnummer.
    SELLER_LEGAL_NAME = os.getenv("SELLER_LEGAL_NAME", "")
    SELLER_VAT_ID = os.getenv("SELLER_VAT_ID", "")
    SELLER_TAX_NUMBER = os.getenv("SELLER_TAX_NUMBER", "")
    SELLER_IBAN = os.getenv("SELLER_IBAN", "")
    SELLER_BIC = os.getenv("SELLER_BIC", "")
    SELLER_BANK = os.getenv("SELLER_BANK", "")
    # Name, unter dem das Konto bei der Bank geführt wird (Empfängerüberprüfung bei
    # Überweisungen); ohne Angabe der Rechnungsname (SELLER_LEGAL_NAME bzw. business.yaml).
    SELLER_ACCOUNT_HOLDER = os.getenv("SELLER_ACCOUNT_HOLDER", "")
    SELLER_PHONE = os.getenv("SELLER_PHONE", "")
    # Absender- und Kontaktadresse in der Rechnung; ohne Angabe die Versandadresse SMTP_FROM.
    SELLER_EMAIL = os.getenv("SELLER_EMAIL", "")
