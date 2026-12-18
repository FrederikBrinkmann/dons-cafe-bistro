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
    SITE_DOMAIN = os.getenv("SITE_DOMAIN", "dons-cafe-bistro.de")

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

    ORDER_METRICS_TOKEN_FILE = os.getenv("ORDER_METRICS_TOKEN_FILE", "")
    MIN_ORDER_AMOUNT = float(os.getenv("MIN_ORDER_AMOUNT", "50"))
    LEAD_TIME_HOURS = int(os.getenv("LEAD_TIME_HOURS", "48"))

    BUSINESS_DATA_FILE = SERVER_DIR / "data" / "business.yaml"

    XRECHNUNG_USER = os.getenv("XRECHNUNG_USER", "")
    XRECHNUNG_PASSWORD = os.getenv("XRECHNUNG_PASSWORD", "")
    XRECHNUNG_VALIDATOR_JAR = os.getenv("XRECHNUNG_VALIDATOR_JAR", "")
    XRECHNUNG_SCENARIOS = os.getenv("XRECHNUNG_SCENARIOS", "")
