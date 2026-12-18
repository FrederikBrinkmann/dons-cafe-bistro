import pytest

from server.app import create_app
from server.config import Config


class TestConfig(Config):
    TESTING = True
    SQLALCHEMY_DATABASE_URI = "sqlite://"


@pytest.fixture
def client():
    return create_app(TestConfig).test_client()


def test_health(client):
    assert client.get("/health").get_json() == {"status": "ok"}


def test_ready(client):
    response = client.get("/ready")
    assert response.status_code == 200
    assert response.get_json() == {"status": "ready"}


def test_ready_fails_without_site_files(tmp_path):
    class NoSite(TestConfig):
        SITE_DIR = tmp_path

    assert create_app(NoSite).test_client().get("/ready").status_code == 503


def test_index_served(client):
    assert client.get("/").status_code == 200
