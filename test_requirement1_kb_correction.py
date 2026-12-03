import os
import tempfile
import unittest

os.environ["DATABASE_URL"] = "sqlite:///:memory:"

from flask import Flask
from flask_login import LoginManager
from werkzeug.security import generate_password_hash

from models import db, Owner, Shop, Customer, Conversation, KnowledgeBase
from routes.authentication import auth_bp
from routes.owner import owner_bp


class Requirement1KnowledgeBaseCorrectionTest(unittest.TestCase):
    def setUp(self):
        self.db_fd, self.db_path = tempfile.mkstemp(prefix="req1_kb_", suffix=".db")
        os.close(self.db_fd)

        self.app = Flask(__name__)
        self.app.config.update(
            SQLALCHEMY_DATABASE_URI=f"sqlite:///{self.db_path}",
            SQLALCHEMY_TRACK_MODIFICATIONS=False,
            SECRET_KEY="test-secret",
            TESTING=True,
        )

        db.init_app(self.app)
        login_manager = LoginManager()
        login_manager.init_app(self.app)
        login_manager.login_view = "auth.login"

        @login_manager.user_loader
        def load_user(owner_id):
            return db.session.get(Owner, int(owner_id))

        @self.app.route("/")
        def home():
            return "home"

        self.app.register_blueprint(auth_bp)
        self.app.register_blueprint(owner_bp)

        self.client = self.app.test_client()
        self.ctx = self.app.app_context()
        self.ctx.push()
        db.create_all()
        self._seed_data()

    def tearDown(self):
        db.session.remove()
        db.drop_all()
        db.engine.dispose()
        self.ctx.pop()
        os.remove(self.db_path)

    def _seed_data(self):
        owner_a = Owner(
            name="Owner A",
            email="owner-a@example.com",
            password=generate_password_hash("password-a"),
        )
        owner_b = Owner(
            name="Owner B",
            email="owner-b@example.com",
            password=generate_password_hash("password-b"),
        )
        db.session.add_all([owner_a, owner_b])
        db.session.flush()

        self.shop_a = Shop(shop_name="Shop A", shop_slug="shop-a", owner_id=owner_a.id)
        self.shop_b = Shop(shop_name="Shop B", shop_slug="shop-b", owner_id=owner_b.id)
        db.session.add_all([self.shop_a, self.shop_b])
        db.session.flush()

        customer_a = Customer(
            shop_id=self.shop_a.id,
            first_name="Alice",
            last_name="A",
            email="alice@example.com",
        )
        customer_b = Customer(
            shop_id=self.shop_b.id,
            first_name="Bob",
            last_name="B",
            email="bob@example.com",
        )
        db.session.add_all([customer_a, customer_b])
        db.session.flush()

        self.conversation_a = Conversation(
            shop_id=self.shop_a.id,
            customer_id=customer_a.id,
            question="What are your hours?",
            ai_answer="We are open 9 to 5.",
        )
        self.conversation_b = Conversation(
            shop_id=self.shop_b.id,
            customer_id=customer_b.id,
            question="What are your hours?",
            ai_answer="We are open 10 to 6.",
        )
        db.session.add_all([self.conversation_a, self.conversation_b])
        db.session.commit()

    def _login(self, email, password):
        response = self.client.post(
            "/login",
            data={"email": email, "password": password},
            follow_redirects=False,
        )
        self.assertEqual(response.status_code, 302)

    def test_repeated_correction_updates_same_shop_entry_only(self):
        self._login("owner-a@example.com", "password-a")

        first = self.client.post(
            f"/owner-rate-answer/{self.conversation_a.id}",
            data={
                "rating": "Bad",
                "correction_reason": "Wrong hours",
                "correct_answer": "We are open 8am to 8pm.",
            },
            follow_redirects=False,
        )
        self.assertEqual(first.status_code, 302)

        second = self.client.post(
            f"/owner-rate-answer/{self.conversation_a.id}",
            data={
                "rating": "Bad",
                "correction_reason": "Still wrong",
                "correct_answer": "We are open 7am to 9pm daily.",
            },
            follow_redirects=False,
        )
        self.assertEqual(second.status_code, 302)

        shop_a_entries = KnowledgeBase.query.filter_by(shop_id=self.shop_a.id).all()
        self.assertEqual(len(shop_a_entries), 1)
        self.assertIn("7am to 9pm daily", shop_a_entries[0].content)
        self.assertIn("What are your hours?", shop_a_entries[0].content)

        # Different shop, same question: should remain separate and unchanged by shop A correction.
        self._login("owner-b@example.com", "password-b")
        other = self.client.post(
            f"/owner-rate-answer/{self.conversation_b.id}",
            data={
                "rating": "Bad",
                "correction_reason": "Different hours",
                "correct_answer": "We are open 10am to 6pm.",
            },
            follow_redirects=False,
        )
        self.assertEqual(other.status_code, 302)

        shop_a_entries_after = KnowledgeBase.query.filter_by(shop_id=self.shop_a.id).all()
        shop_b_entries = KnowledgeBase.query.filter_by(shop_id=self.shop_b.id).all()
        self.assertEqual(len(shop_a_entries_after), 1)
        self.assertIn("7am to 9pm daily", shop_a_entries_after[0].content)
        self.assertEqual(len(shop_b_entries), 1)
        self.assertIn("10am to 6pm", shop_b_entries[0].content)
        self.assertNotIn("7am to 9pm daily", shop_b_entries[0].content)


if __name__ == "__main__":
    unittest.main()