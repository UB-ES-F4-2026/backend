"""Textos que l'API ha de rebutjar amb un 422 i sense desar res: NUL i Unicode invàlid."""
import json
import unittest

from sqlalchemy import func, select

from app.models.announcement import Announcement
from app.models.promoting_entity import PromotingEntity
from app.models.user import User
from tests.integration_support import IntegrationTestCase, new_email, opportunity_body


class InvalidTextIntegrationTest(IntegrationTestCase):
    database_prefix = "invalid_text_test_"

    def assert_rejected(self, response, *loc):
        """422 amb un únic error al camp indicat i sense el valor rebut."""
        self.assertEqual(response.status_code, 422, response.text)
        [error] = response.json()["detail"]
        self.assertEqual(error["loc"], list(loc))
        self.assertTrue(error["msg"])
        self.assertNotIn("input", error)

    def post_json(self, client, path, body):
        # `json.dumps` escapa el Unicode invàlid (`\ud800`), que httpx no pot codificar.
        return client.post(
            path, content=json.dumps(body), headers={"content-type": "application/json"}
        )

    def test_invalid_unicode_is_a_validation_error(self):
        email = new_email()
        body = {
            "email": email,
            "first_name": "Ana",
            "phone": "+34612345678",
            "password": "correct-horse",
        }
        for path, field in (
            ("/api/auth/register", "password"),
            ("/api/auth/register", "first_name"),
            ("/api/auth/login", "password"),
        ):
            with self.subTest(path=path, field=field):
                response = self.post_json(
                    self.anonymous, path, {**body, field: "correct-horse\ud800"}
                )
                self.assert_rejected(response, "body", field)
        with self.Session() as db:
            self.assertIsNone(db.scalar(select(User).where(User.email == email)))

    def test_invalid_unicode_in_an_unknown_field_name_is_a_validation_error(self):
        moderator = self.new_actor()
        with self.Session() as db:
            db.get(User, moderator.id).is_moderator = True
            db.commit()
        response = self.post_json(
            moderator.client,
            "/api/moderation/acquisitions/1/complete",
            {"external_operation_confirmed": True, "\ud800": 1},
        )
        self.assert_rejected(response, "body")

    def test_validation_errors_do_not_return_the_password(self):
        # Si falta un camp, FastAPI posa a `input` tot el cos rebut, contrasenya inclosa.
        response = self.anonymous.post(
            "/api/auth/register", json={"email": new_email(), "password": "my-secret-password"}
        )
        self.assertEqual(response.status_code, 422)
        self.assertNotIn("my-secret-password", response.text)

        response = self.anonymous.post(
            "/api/auth/login", json={"email": new_email(), "password": "s3cret" * 20}
        )
        self.assert_rejected(response, "body", "password")
        self.assertNotIn("s3cret", response.text)

    def test_registration_rejects_null_characters(self):
        email = new_email()
        for changes, loc in (
            ({"first_name": "A\0"}, ("first_name",)),
            ({"last_name": "A\0"}, ("last_name",)),
            ({"promoting_entity": {"legal_name": "A\0"}}, ("promoting_entity", "legal_name")),
        ):
            with self.subTest(loc=loc):
                self.assert_rejected(
                    self.register(self.anonymous, email, **changes), "body", *loc
                )
        with self.Session() as db:
            self.assertIsNone(db.scalar(select(User).where(User.email == email)))

    def test_promoting_entity_rejects_null_characters(self):
        actor = self.new_actor()
        response = actor.client.post("/api/promotingentity", json={"legal_name": "A\0"})
        self.assert_rejected(response, "body", "legal_name")
        with self.Session() as db:
            self.assertIsNone(db.get(PromotingEntity, actor.id))

    def test_opportunity_and_announcement_reject_null_characters(self):
        promoter = self.new_actor(promoter=True)
        self.assert_rejected(
            self.post_opportunity(promoter.client, opportunity_body(title="A\0")), "title"
        )
        self.assertEqual(self.opportunities_of(promoter.id), [])

        opportunity = self.create_opportunity(promoter, publish=True)
        path = f"/api/opportunities/{opportunity['id']}"
        response = promoter.client.patch(
            path, files=[("metadata", (None, json.dumps({"title": "A\0"})))]
        )
        self.assert_rejected(response, "title")
        [stored] = self.opportunities_of(promoter.id)
        self.assertEqual(stored.title, opportunity["title"])

        response = promoter.client.post(
            f"{path}/announcements", json={"title": "Títol", "message": "A\0"}
        )
        self.assert_rejected(response, "body", "message")
        with self.Session() as db:
            self.assertEqual(
                db.scalar(
                    select(func.count())
                    .select_from(Announcement)
                    .where(Announcement.opportunity_id == opportunity["id"])
                ),
                0,
            )


if __name__ == "__main__":
    unittest.main()
