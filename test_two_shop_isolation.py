import os
import tempfile
import unittest
from datetime import datetime
from unittest.mock import patch

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

from flask import Flask
from flask_login import LoginManager
from werkzeug.security import generate_password_hash

from models import (
    db,
    Owner,
    Shop,
    Customer,
    Conversation,
    PendingQuestion,
    KnowledgeBase,
    EmailDelivery,
)
from routes.authentication import auth_bp
from routes.shop import shop_bp
from routes.knowledge import knowledge_bp
from routes.owner import owner_bp


class TwoShopIsolationTest(unittest.TestCase):
    def setUp(self):
        self.db_fd, self.db_path = tempfile.mkstemp(prefix="two_shop_iso_", suffix=".db")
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

        # Stub endpoint required by my_shop.html template links.
        @self.app.route("/s/<shop_slug>", endpoint="customer.customer_register")
        def customer_customer_register_stub(shop_slug):
            return "stub"

        self.app.register_blueprint(auth_bp)
        self.app.register_blueprint(shop_bp)
        self.app.register_blueprint(knowledge_bp)
        self.app.register_blueprint(owner_bp)

        self.client = self.app.test_client()
        self.ctx = self.app.app_context()
        self.ctx.push()
        db.create_all()
        self._seed()

    def tearDown(self):
        db.session.remove()
        db.drop_all()
        db.engine.dispose()
        self.ctx.pop()
        os.remove(self.db_path)

    def _seed(self):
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

        cust_a = Customer(shop_id=self.shop_a.id, first_name="Alice", last_name="A", email="a@a.com")
        cust_b = Customer(shop_id=self.shop_b.id, first_name="Bob", last_name="B", email="b@b.com")
        db.session.add_all([cust_a, cust_b])
        db.session.flush()

        self.conv_a = Conversation(
            shop_id=self.shop_a.id, customer_id=cust_a.id, question="A question?", ai_answer="A answer"
        )
        self.conv_b = Conversation(
            shop_id=self.shop_b.id, customer_id=cust_b.id, question="B question?", ai_answer="B answer"
        )
        db.session.add_all([self.conv_a, self.conv_b])
        db.session.flush()

        self.pending_a = PendingQuestion(
            shop_id=self.shop_a.id, conversation_id=self.conv_a.id, status="Pending"
        )
        self.pending_b = PendingQuestion(
            shop_id=self.shop_b.id, conversation_id=self.conv_b.id, status="Pending"
        )
        db.session.add_all([self.pending_a, self.pending_b])
        db.session.flush()

        self.delivery_a = EmailDelivery(
            shop_id=self.shop_a.id,
            pending_question_id=self.pending_a.id,
            conversation_id=self.conv_a.id,
            recipient="a@a.com",
            subject="A subject",
            text_body="A text",
            html_body="<p>A</p>",
            status="Failed",
            attempts=1,
            last_error="fail",
        )
        self.delivery_b = EmailDelivery(
            shop_id=self.shop_b.id,
            pending_question_id=self.pending_b.id,
            conversation_id=self.conv_b.id,
            recipient="b@b.com",
            subject="B subject",
            text_body="B text",
            html_body="<p>B</p>",
            status="Failed",
            attempts=1,
            last_error="fail",
        )
        db.session.add_all([self.delivery_a, self.delivery_b])

        self.kb_a = KnowledgeBase(shop_id=self.shop_a.id, content="Question: A kb?\nAnswer: A kb")
        self.kb_b = KnowledgeBase(shop_id=self.shop_b.id, content="Question: B kb?\nAnswer: B kb")
        db.session.add_all([self.kb_a, self.kb_b])
        db.session.commit()

    def _login(self, email, password):
        resp = self.client.post("/login", data={"email": email, "password": password}, follow_redirects=False)
        self.assertEqual(resp.status_code, 302)

    def _snapshot(self):
        return {
            "shops": [(s.id, s.owner_id, s.shop_name) for s in Shop.query.order_by(Shop.id).all()],
            "kb": [(k.id, k.shop_id, k.content) for k in KnowledgeBase.query.order_by(KnowledgeBase.id).all()],
            "conv": [
                (c.id, c.shop_id, c.question, c.ai_answer, c.rating, c.correct_answer)
                for c in Conversation.query.order_by(Conversation.id).all()
            ],
            "pending": [
                (p.id, p.shop_id, p.status, p.owner_answer) for p in PendingQuestion.query.order_by(PendingQuestion.id).all()
            ],
            "deliveries": [
                (d.id, d.shop_id, d.status, d.attempts) for d in EmailDelivery.query.order_by(EmailDelivery.id).all()
            ],
        }

    def test_owner_a_cannot_view_modify_or_delete_shop_b_data(self):
        self._login("owner-a@example.com", "password-a")
        before = self._snapshot()

        # VIEW: Owner A should not see Shop B pages/data
        r = self.client.get("/my-shop")
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"Shop A", r.data)
        self.assertNotIn(b"Shop B", r.data)

        for path in [
            f"/pending-questions/{self.shop_b.id}",
            f"/email-deliveries/{self.shop_b.id}",
            f"/rate-answers/{self.shop_b.id}",
            f"/add-knowledge/{self.shop_b.id}",
        ]:
            resp = self.client.get(path)
            self.assertIn(resp.status_code, (403, 404), path)

        # MODIFY: Owner A attempts against Shop B should be denied and not change data
        resp = self.client.post(
            f"/add-knowledge/{self.shop_b.id}",
            data={"content": "Question: Injected?\nAnswer: Injected"},
        )
        self.assertIn(resp.status_code, (403, 404))

        resp = self.client.post(f"/answer-question/{self.pending_b.id}", data={"owner_answer": "Hacked"})
        self.assertEqual(resp.status_code, 403)

        resp = self.client.post(f"/retry-email/{self.delivery_b.id}")
        self.assertEqual(resp.status_code, 403)

        resp = self.client.post(
            f"/owner-rate-answer/{self.conv_b.id}",
            data={"rating": "Bad", "correction_reason": "bad", "correct_answer": "Hacked"},
        )
        self.assertEqual(resp.status_code, 403)

        # DELETE: no owner delete routes exist for shop data; DELETE method should not be allowed
        delete_targets = [
            f"/add-knowledge/{self.shop_b.id}",
            f"/pending-questions/{self.shop_b.id}",
            f"/answer-question/{self.pending_b.id}",
            f"/email-deliveries/{self.shop_b.id}",
            f"/retry-email/{self.delivery_b.id}",
            f"/rate-answers/{self.shop_b.id}",
            f"/owner-rate-answer/{self.conv_b.id}",
        ]
        for path in delete_targets:
            resp = self.client.delete(path)
            self.assertIn(resp.status_code, (403, 404, 405), path)

        after = self._snapshot()
        self.assertEqual(before, after, "Shop B data must remain unchanged after Owner A attempts")

    @patch("routes.owner.send_answer_email", return_value=True)
    def test_owner_b_can_access_their_own_data(self, mock_send):
        self._login("owner-b@example.com", "password-b")

        # View own pages
        r = self.client.get("/my-shop")
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"Shop B", r.data)
        self.assertNotIn(b"Shop A", r.data)

        r = self.client.get(f"/pending-questions/{self.shop_b.id}")
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"B question?", r.data)

        r = self.client.get(f"/email-deliveries/{self.shop_b.id}")
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"b@b.com", r.data)

        r = self.client.get(f"/rate-answers/{self.shop_b.id}")
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"B question?", r.data)

        r = self.client.get(f"/add-knowledge/{self.shop_b.id}")
        self.assertEqual(r.status_code, 200)

        # Modify own data
        r = self.client.post(
            f"/add-knowledge/{self.shop_b.id}",
            data={"content": "Question: B new?\nAnswer: B new"},
            follow_redirects=False,
        )
        self.assertEqual(r.status_code, 302)
        self.assertTrue(
            KnowledgeBase.query.filter_by(shop_id=self.shop_b.id, content="Question: B new?\nAnswer: B new").first()
        )

        r = self.client.post(
            f"/owner-rate-answer/{self.conv_b.id}",
            data={"rating": "Bad", "correction_reason": "wrong", "correct_answer": "B corrected"},
            follow_redirects=False,
        )
        self.assertEqual(r.status_code, 302)
        conv_b = db.session.get(Conversation, self.conv_b.id)
        self.assertEqual(conv_b.correct_answer, "B corrected")

        r = self.client.post(f"/retry-email/{self.delivery_b.id}", follow_redirects=False)
        self.assertEqual(r.status_code, 302)

        r = self.client.post(
            f"/answer-question/{self.pending_b.id}",
            data={"owner_answer": "B owner answer"},
            follow_redirects=False,
        )
        self.assertEqual(r.status_code, 302)
        pending_b = db.session.get(PendingQuestion, self.pending_b.id)
        self.assertEqual(pending_b.status, "Answered")


if __name__ == "__main__":
    unittest.main()