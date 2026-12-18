from server.app import create_app
from server.config import Config
from server.extensions import db
from server.models import Order


def test_sqlite_order_ids_are_not_reused_after_deletion(tmp_path):
    class TestConfig(Config):
        TESTING = True
        SQLALCHEMY_DATABASE_URI = f"sqlite:///{tmp_path / 'orders.db'}"

    app = create_app(TestConfig)
    with app.app_context():
        order = Order(customer_name="Synthetic", email="test@example.org", method="Abholung",
                      pickup_date="2030-01-01", items_json="[]", delivery_fee=0,
                      total_estimate=0, agb_accepted=True, status="neu")
        db.session.add(order)
        db.session.commit()
        first_id = order.id
        db.session.delete(order)
        db.session.commit()
        db.session.remove()
        db.engine.dispose()
        db.create_all()
        replacement = Order(customer_name="Synthetic", email="test@example.org", method="Abholung",
                            pickup_date="2030-01-01", items_json="[]", delivery_fee=0,
                            total_estimate=0, agb_accepted=True, status="neu")
        db.session.add(replacement)
        db.session.commit()
        assert replacement.id > first_id
