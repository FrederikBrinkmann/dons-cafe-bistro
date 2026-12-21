import pytest

from server.config import Config


@pytest.fixture(autouse=True)
def invoice_archive(tmp_path, monkeypatch):
    """Jeder Test legt Rechnungen in einem eigenen Ordner ab, nie in server/instance."""
    path = tmp_path / "invoices"
    monkeypatch.setattr(Config, "INVOICE_ARCHIVE_DIR", str(path))
    return path
