import pytest

from server.app import create_app
from server.config import Config


class TestConfig(Config):
    TESTING = True
    SQLALCHEMY_DATABASE_URI = "sqlite://"


@pytest.fixture
def client():
    return create_app(TestConfig).test_client()


@pytest.mark.parametrize("path", ["/", "/agb", "/api/order-slots", "/health"])
def test_security_headers_on_every_response(client, path):
    headers = client.get(path).headers
    assert headers["Strict-Transport-Security"].startswith("max-age=")
    assert headers["X-Frame-Options"] == "DENY"
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert "frame-ancestors 'none'" in headers["Content-Security-Policy"]
    assert "Referrer-Policy" in headers


def test_security_headers_on_error_responses(client):
    response = client.post("/api/orders", json={})
    assert response.status_code == 400
    assert "Content-Security-Policy" in response.headers
