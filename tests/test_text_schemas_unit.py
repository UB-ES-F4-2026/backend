"""Proves unitàries del text que es desa a PostgreSQL, que no admet el caràcter NUL."""
import unittest
from datetime import UTC, datetime, timedelta

from pydantic import TypeAdapter, ValidationError

from app.schemas.announcement import AnnouncementCreate
from app.schemas.auth import RegisterRequest
from app.schemas.opportunity import OpportunityCreate, OpportunityUpdate
from app.schemas.promoting_entity import PromotingEntityCreate
from app.schemas.text import StorableText


class StorableTextTest(unittest.TestCase):
    def test_accepts_any_text_without_null_characters(self):
        adapter = TypeAdapter(StorableText)
        for value in ("", "Núria Example", "línia\n\tnova", "😀"):
            with self.subTest(value=value):
                self.assertEqual(adapter.validate_python(value), value)

    def test_rejects_null_characters_in_any_position(self):
        adapter = TypeAdapter(StorableText)
        for value in ("\0", "\0Ana", "A\0na", "Ana\0"):
            with self.subTest(value=value):
                with self.assertRaises(ValidationError):
                    adapter.validate_python(value)

    def test_announcements_still_reject_blank_text(self):
        valid = {"title": "  Títol ", "message": " Text\n"}
        announcement = AnnouncementCreate(**valid)
        self.assertEqual((announcement.title, announcement.message), ("Títol", "Text"))
        for field in valid:
            for value in ("", "   ", "\n\t "):
                with self.subTest(field=field, value=value):
                    with self.assertRaises(ValidationError):
                        AnnouncementCreate(**{**valid, field: value})

    def test_every_stored_text_field_rejects_null_characters(self):
        location = {"municipality": "Girona", "province": "Girona", "country": "Espanya"}
        cases = (
            (
                RegisterRequest,
                {
                    "email": "ada@example.com",
                    "first_name": "Ada",
                    "last_name": "Lovelace",
                    "phone": "+34612345678",
                    "password": "password1",
                },
                # El telèfon no hi és: es desa normalitzat a E.164, només amb dígits.
                ("email", "first_name", "last_name"),
            ),
            (
                PromotingEntityCreate,
                {"legal_name": "Ada SL", "location": "Girona", "image_url": "https://example.com"},
                ("legal_name", "location", "image_url"),
            ),
            (AnnouncementCreate, {"title": "Títol", "message": "Text"}, ("title", "message")),
            (
                OpportunityCreate,
                {
                    "type": "equity",
                    "title": "Cervesera",
                    "description": "Ampliació",
                    "location": location,
                    "target_amount_cents": 100_000,
                    "minimum_contribution_cents": 1_000,
                    "deadline": datetime.now(UTC) + timedelta(days=30),
                    "business": {
                        "sector": "technology",
                        "phase": "growth",
                        "pre_investment_valuation_cents": 900_000,
                    },
                },
                ("title", "description"),
            ),
            (
                OpportunityUpdate,
                {"title": "Cervesera", "description": "Ampliació"},
                ("title", "description"),
            ),
            *(
                (
                    OpportunityUpdate,
                    {"location": location},
                    (("location", component),),
                )
                for component in location
            ),
        )
        for schema, valid, fields in cases:
            schema.model_validate(valid)  # Control: sense NUL, les dades són vàlides.
            for field in fields:
                with self.subTest(schema=schema.__name__, field=field):
                    if isinstance(field, tuple):
                        parent, child = field
                        payload = {parent: {**valid[parent], child: "a\0b"}}
                        expected = field
                    else:
                        payload = {**valid, field: valid[field] + "\0"}
                        expected = (field,)
                    with self.assertRaises(ValidationError) as caught:
                        schema.model_validate(payload)
                    self.assertEqual(
                        [error["loc"] for error in caught.exception.errors()], [expected]
                    )


if __name__ == "__main__":
    unittest.main()
