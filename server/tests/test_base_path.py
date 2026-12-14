import re
import unittest
from datetime import datetime, timedelta
from html.parser import HTMLParser
from unittest.mock import patch
from urllib.parse import urljoin, urlsplit

from werkzeug.middleware.dispatcher import DispatcherMiddleware
from werkzeug.test import Client
from werkzeug.wrappers import Response

from server.app import create_app
from server.config import Config
from server.extensions import db
from server.models import Order


class TestConfig(Config):
    TESTING = True
    SQLALCHEMY_DATABASE_URI = "sqlite://"


class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.urls = []

    def handle_starttag(self, tag, attrs):
        self.urls.extend(value for key, value in attrs if key in ("href", "src") and value)


class BasePathTest(unittest.TestCase):
    def setUp(self):
        self.app = create_app(TestConfig)
        mounted = DispatcherMiddleware(self.app, {"/dons": self.app})
        self.client = Client(mounted, Response)

    def tearDown(self):
        with self.app.app_context():
            db.session.remove()
            db.drop_all()
            db.engine.dispose()

    def get_page(self, path):
        response = self.client.get(path)
        response.get_data()
        response.close()
        return response

    def test_links_assets_and_order_submission_at_both_mounts(self):
        for prefix in ("", "/dons"):
            with self.subTest(prefix=prefix):
                page_url = f"http://localhost{prefix}/"
                response = self.get_page(f"{prefix}/")
                self.assertEqual(response.status_code, 200)
                html = response.get_data(as_text=True)
                match = re.search(r"var ORDER_ENDPOINT='([^']+)'", html)
                self.assertIsNotNone(match)
                order_url = urljoin(page_url, match.group(1))
                self.assertEqual(urlsplit(order_url).path, f"{prefix}/api/orders")

                links = Links()
                links.feed(html)
                for relative in ("assets/logo-mark-white.png", "assets/bagels.jpg",
                                 "agb.html", "impressum.html"):
                    self.assertIn(relative, links.urls)
                    url = urlsplit(urljoin(page_url, relative)).path
                    self.assertEqual(self.get_page(url).status_code, 200, url)
                for legal in ("agb.html", "impressum.html"):
                    legal_url = urljoin(page_url, legal)
                    legal_page = self.get_page(urlsplit(legal_url).path)
                    legal_links = Links()
                    legal_links.feed(legal_page.get_data(as_text=True))
                    self.assertIn("index.html", legal_links.urls)
                    for relative in ("index.html", "assets/logo-mark-white.png"):
                        url = urlsplit(urljoin(legal_url, relative)).path
                        self.assertEqual(self.get_page(url).status_code, 200, url)
                for route in ("agb", "impressum", "health"):
                    self.assertEqual(self.get_page(f"{prefix}/{route}").status_code, 200)

                invalid = self.client.post(urlsplit(order_url).path, json={})
                self.assertEqual(invalid.status_code, 400)
                payload = {
                    "customer_name": "Test",
                    "email": "test@example.com",
                    "items": [{"name": "Bagel", "qty": 10, "unit_price": 6}],
                    "pickup_date": (datetime.now() + timedelta(days=7)).strftime("%Y-%m-%d"),
                    "pickup_time": "12:00",
                    "agb_accepted": True,
                }
                with patch("server.services.orders.matrix_chat.send_order_to_chef", return_value=True) as notify:
                    result = self.client.post(urlsplit(order_url).path, json=payload)
                self.assertEqual(result.status_code, 201)
                self.assertEqual(result.json["status"], "neu")
                notify.assert_called_once()
                with self.app.app_context():
                    self.assertIsNotNone(db.session.get(Order, result.json["order_id"]))


if __name__ == "__main__":
    unittest.main()
