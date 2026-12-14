"""Register, login and session validation against an isolated, freshly migrated database."""
import unittest
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app.core.security import (
    SESSION_COOKIE,
    generate_session_token,
    hash_password,
    hash_session_token,
)
from app.database import engine, get_db
from app.main import app
from app.models.promoting_entity import PromotingEntity
from app.models.session import SESSION_IDLE_TIMEOUT, UserSession
from app.models.user import User
from app.models.wallet import Wallet


class AuthTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.database = "auth_test_" + uuid4().hex
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            connection.execute(text(f'CREATE DATABASE "{cls.database}"'))
        cls.isolated = create_engine(engine.url.set(database=cls.database))
        config = Config("/app/alembic.ini")
        with cls.isolated.begin() as connection:
            config.attributes["connection"] = connection
            command.upgrade(config, "head")

        cls.Session = sessionmaker(bind=cls.isolated, autoflush=False, expire_on_commit=False)

        def override_get_db():
            with cls.Session() as session:
                yield session

        app.dependency_overrides[get_db] = override_get_db

    @classmethod
    def tearDownClass(cls):
        app.dependency_overrides.clear()
        cls.isolated.dispose()
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            connection.execute(text(f'DROP DATABASE "{cls.database}" WITH (FORCE)'))

    def setUp(self):
        # A fresh cookie jar per test. HTTPS, because the client only sends Secure cookies over it.
        self.client = TestClient(app, base_url="https://testserver")

    def register(
        self,
        email,
        password="correct-horse",
        first_name="Ana",
        last_name="Example",
        phone="+34612345678",
        promoting_entity=None,
    ):
        body: dict[str, object] = {
            "email": email,
            "password": password,
            "first_name": first_name,
            "last_name": last_name,
            "phone": phone,
        }
        if promoting_entity is not None:
            body["promoting_entity"] = promoting_entity
        return self.client.post(
            "/api/auth/register",
            json=body,
        )

    def login(self, email, password="correct-horse"):
        return self.client.post("/api/auth/login", json={"email": email, "password": password})

    def me(self, token=None):
        headers = {"Cookie": f"{SESSION_COOKIE}={token}"} if token else None
        return self.client.get("/api/auth/me", headers=headers)

    def new_email(self):
        return f"{uuid4().hex}@example.com"

    def sessions_of(self, email):
        with self.Session() as db:
            user_id = db.scalar(select(User.id).where(User.email == email))
            return db.scalars(select(UserSession).where(UserSession.user_id == user_id)).all()

    def assert_about(self, actual, expected):
        self.assertLess(abs(actual - expected), timedelta(seconds=5))

    def test_register_login_and_me(self):
        email = f"Ana.{uuid4().hex}@Example.com"
        response = self.register(email)
        self.assertEqual(response.status_code, 201)
        body = response.json()
        self.assertEqual(body["email"], email.lower())
        self.assertEqual(body["first_name"], "Ana")
        self.assertEqual(body["last_name"], "Example")
        self.assertEqual(body["phone"], "+34612345678")
        self.assertFalse(body["is_promoter"])
        self.assertNotIn("password", body)
        self.assertNotIn("hashed_password", body)
        with self.Session() as db:
            user = db.scalar(select(User).where(User.email == email.lower()))
            self.assertIsNotNone(user.wallet)
            self.assertEqual(user.wallet.available_cents, 0)

        response = self.login(email.lower())
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["email"], email.lower())
        self.assertNotIn("entity", response.json())

        # The client sends the cookie back on its own.
        response = self.client.get("/api/auth/me")
        self.assertEqual(response.status_code, 200)
        me_body = response.json()
        self.assertEqual(me_body["email"], email.lower())
        self.assertEqual(me_body["first_name"], "Ana")
        self.assertEqual(me_body["last_name"], "Example")
        self.assertEqual(me_body["phone"], "+34612345678")
        self.assertFalse(me_body["is_promoter"])
        self.assertIsNone(me_body["entity"])

    def test_register_promoter_and_identify_account_after_login(self):
        email = self.new_email()
        response = self.register(
            email,
            promoting_entity={
                "legal_name": "  Promocions SL  ",
                "founding_year": 2018,
                "location": "Barcelona",
            },
        )
        self.assertEqual(response.status_code, 201, response.text)
        self.assertTrue(response.json()["is_promoter"])

        with self.Session() as db:
            user = db.scalar(select(User).where(User.email == email))
            self.assertIsNotNone(user)
            self.assertEqual(user.promoting_entity.legal_name, "Promocions SL")
            self.assertEqual(user.promoting_entity.founding_year, 2018)
            self.assertEqual(user.promoting_entity.location, "Barcelona")

        login = self.login(email)
        self.assertEqual(login.status_code, 200)
        self.assertTrue(login.json()["is_promoter"])
        me_body = self.client.get("/api/auth/me").json()
        self.assertTrue(me_body["is_promoter"])
        self.assertEqual(
            me_body["entity"],
            {
                "legal_name": "Promocions SL",
                "founding_year": 2018,
                "location": "Barcelona",
            },
        )

    def test_register_promoter_without_optional_year_or_location(self):
        response = self.register(
            self.new_email(),
            promoting_entity={"legal_name": "Promocions SL"},
        )
        self.assertEqual(response.status_code, 201, response.text)
        self.assertTrue(response.json()["is_promoter"])
        user_id = response.json()["id"]

        with self.Session() as db:
            entity = db.get(PromotingEntity, user_id)
            self.assertIsNotNone(entity)
            self.assertIsNone(entity.founding_year)
            self.assertIsNone(entity.location)
        self.login(response.json()["email"])
        self.assertEqual(
            self.client.get("/api/auth/me").json()["entity"],
            {
                "legal_name": "Promocions SL",
                "founding_year": None,
                "location": None,
            },
        )

    def test_register_promoter_requires_legal_name(self):
        for entity_data in ({}, {"legal_name": "   "}):
            with self.subTest(entity_data=entity_data):
                response = self.register(
                    self.new_email(),
                    promoting_entity=entity_data,
                )
                self.assertEqual(response.status_code, 422)

    def test_register_rejects_non_four_digit_or_future_founding_year(self):
        for year in (999, 10_000, datetime.now(UTC).year + 1):
            with self.subTest(year=year):
                response = self.register(
                    self.new_email(),
                    promoting_entity={
                        "legal_name": "Promocions SL",
                        "founding_year": year,
                    },
                )
                self.assertEqual(response.status_code, 422)

    def test_promoter_registration_rolls_back_user_and_wallet_on_entity_failure(self):
        email = self.new_email()
        # Raó social pròpia: altres proves de la classe registren «Promocions SL».
        legal_name = f"Rollback {uuid4().hex} SL"

        def fail_entity_insert(mapper, connection, target):
            raise IntegrityError(
                "insert promoting_entities", {}, RuntimeError("forced failure")
            )

        event.listen(PromotingEntity, "before_insert", fail_entity_insert)
        try:
            response = self.register(
                email,
                promoting_entity={"legal_name": legal_name},
            )
        finally:
            event.remove(PromotingEntity, "before_insert", fail_entity_insert)

        self.assertEqual(response.status_code, 409)
        with self.Session() as db:
            self.assertIsNone(db.scalar(select(User).where(User.email == email)))
            self.assertIsNone(
                db.scalar(select(Wallet).join(User).where(User.email == email)),
            )
            self.assertIsNone(
                db.scalar(
                    select(PromotingEntity).where(
                        PromotingEntity.legal_name == legal_name
                    )
                )
            )

    def test_login_creates_session_and_sets_secure_cookie(self):
        email = self.new_email()
        self.register(email)
        response = self.login(email)

        cookie = response.headers["set-cookie"].lower()
        self.assertTrue(cookie.startswith(f"{SESSION_COOKIE}="))
        for attribute in ("httponly", "secure", "samesite=lax"):
            self.assertIn(attribute, cookie)

        token = response.cookies[SESSION_COOKIE]
        [session] = self.sessions_of(email)
        self.assertEqual(session.token, hash_session_token(token))
        self.assertNotEqual(session.token, token)
        self.assert_about(session.expires_at, datetime.now(UTC) + SESSION_IDLE_TIMEOUT)

    def test_token_never_appears_in_url_or_body(self):
        email = self.new_email()
        self.register(email)
        response = self.login(email)
        token = response.cookies[SESSION_COOKIE]
        self.assertNotIn("location", response.headers)
        self.assertNotIn(token, str(response.url))
        self.assertNotIn(token, response.text)

    def test_each_login_gets_a_different_token(self):
        email = self.new_email()
        self.register(email)
        first = self.login(email).cookies[SESSION_COOKIE]
        second = self.login(email).cookies[SESSION_COOKIE]
        self.assertNotEqual(first, second)
        self.assertEqual(len(self.sessions_of(email)), 2)

    def test_duplicate_email_is_rejected(self):
        email = self.new_email()
        self.assertEqual(self.register(email).status_code, 201)
        self.assertEqual(self.register(email.upper()).status_code, 409)

    def test_invalid_registration_data(self):
        self.assertEqual(self.register("not-an-email").status_code, 422)
        self.assertEqual(self.register("short@example.com", "1234567").status_code, 422)

    def test_registration_requires_profile_fields(self):
        response = self.client.post(
            "/api/auth/register",
            json={"email": self.new_email(), "password": "correct-horse"},
        )
        self.assertEqual(response.status_code, 422)

    def test_register_converts_empty_last_name_to_null(self):
        for last_name in ("", "   "):
            with self.subTest(last_name=repr(last_name)):
                response = self.register(self.new_email(), last_name=last_name)
                self.assertEqual(response.status_code, 201)
                self.assertIsNone(response.json()["last_name"])

    def test_failed_login_creates_no_session_or_cookie(self):
        email = self.new_email()
        self.register(email)
        response = self.login(email, "wrong-password")
        self.assertEqual(response.status_code, 401)
        self.assertNotIn("set-cookie", response.headers)
        self.assertEqual(self.sessions_of(email), [])
        self.assertEqual(self.login("nobody@example.com").status_code, 401)

    def test_login_rejects_password_longer_than_72_characters(self):
        response = self.login("nobody@example.com", "a" * 73)
        self.assertEqual(response.status_code, 422)

    def test_register_rejects_non_ascii_password_without_creating_the_user(self):
        for password in ("ñ" * 40, "ñ" * 36, "contraseña"):
            with self.subTest(password=password):
                email = self.new_email()
                response = self.register(email, password)
                self.assertEqual(response.status_code, 422)
                self.assertEqual(response.json()["detail"][0]["loc"], ["body", "password"])
                with self.Session() as db:
                    self.assertIsNone(db.scalar(select(User).where(User.email == email)))

    def test_register_and_login_with_72_ascii_characters(self):
        email = self.new_email()
        self.assertEqual(self.register(email, "a" * 72).status_code, 201)
        self.assertEqual(self.login(email, "a" * 72).status_code, 200)

    def test_login_with_password_over_72_bytes_is_unauthorized(self):
        email = self.new_email()
        self.assertEqual(self.register(email).status_code, 201)
        for login_email in (email, self.new_email()):
            with self.subTest(registered=login_email == email):
                response = self.login(login_email, "ñ" * 40)
                self.assertEqual(response.status_code, 401)
                self.assertNotIn("set-cookie", response.headers)
        self.assertEqual(self.sessions_of(email), [])

    def test_login_still_works_for_accounts_with_a_non_ascii_password(self):
        email = self.new_email()
        self.assertEqual(self.register(email).status_code, 201)
        with self.Session() as db:
            user = db.scalar(select(User).where(User.email == email))
            user.hashed_password = hash_password("contraseña")
            db.commit()
        self.assertEqual(self.login(email, "contraseña").status_code, 200)

    def test_register_rejects_phone_with_invalid_format(self):
        for phone in ("12345", "invalid-phone"):
            with self.subTest(phone=phone):
                response = self.register(self.new_email(), phone=phone)
                self.assertEqual(response.status_code, 422)

    def test_register_normalizes_valid_phone_to_e164(self):
        response = self.register(self.new_email(), phone="+34 612 345 678")
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["phone"], "+34612345678")

    def test_missing_or_invalid_token_is_unauthorized(self):
        self.assertEqual(self.me().status_code, 401)
        self.assertEqual(self.me(generate_session_token()).status_code, 401)

    def test_expired_session_is_unauthorized(self):
        email = self.new_email()
        self.register(email)
        token = self.login(email).cookies[SESSION_COOKIE]
        with self.Session() as db:
            db.execute(
                UserSession.__table__.update()
                .where(UserSession.token == hash_session_token(token))
                .values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
            )
            db.commit()
        response = self.me(token)
        self.assertEqual(response.status_code, 401)
        self.assertIn("session=", response.headers["set-cookie"].lower())
        self.assertEqual(self.sessions_of(email), [])

    def test_logout_deletes_session_and_cookie(self):
        email = self.new_email()
        self.register(email)
        token = self.login(email).cookies[SESSION_COOKIE]

        response = self.client.post("/api/auth/logout")

        self.assertEqual(response.status_code, 204)
        self.assertIn("max-age=0", response.headers["set-cookie"].lower())
        self.assertEqual(self.sessions_of(email), [])
        self.assertEqual(self.me(token).status_code, 401)

    def test_logout_requires_an_active_session(self):
        response = self.client.post("/api/auth/logout")

        self.assertEqual(response.status_code, 401)

    def test_valid_request_renews_expiry_to_now_plus_60_minutes(self):
        email = self.new_email()
        self.register(email)
        token = self.login(email).cookies[SESSION_COOKIE]
        with self.Session() as db:
            db.execute(
                UserSession.__table__.update()
                .where(UserSession.token == hash_session_token(token))
                .values(expires_at=datetime.now(UTC) + timedelta(minutes=5))
            )
            db.commit()

        self.assertEqual(self.me(token).status_code, 200)
        [session] = self.sessions_of(email)
        self.assert_about(session.expires_at, datetime.now(UTC) + SESSION_IDLE_TIMEOUT)

    def test_session_of_deleted_user_is_unauthorized(self):
        email = self.new_email()
        self.register(email)
        token = self.login(email).cookies[SESSION_COOKIE]
        with self.Session() as db:
            db.delete(db.scalar(select(User).where(User.email == email)))
            db.commit()
        self.assertEqual(self.me(token).status_code, 401)


if __name__ == "__main__":
    unittest.main()
