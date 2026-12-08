"""Migració de completed_at: preservació, restricció i reversibilitat."""

from datetime import UTC, datetime
from alembic import command
from alembic.config import Config
from sqlalchemy import inspect
from sqlalchemy.exc import IntegrityError
from app.models.commitment import Commitment
from tests.integration_support import IntegrationTestCase


class CompletionMigrationTest(IntegrationTestCase):
    def migrate(self, direction, revision):
        config = Config("/app/alembic.ini")
        with self.isolated.begin() as connection:
            config.attributes["connection"] = connection
            getattr(command, direction)(config, revision)

    def test_upgrade_preserves_reserves_and_completed_cannot_also_be_retired(self):
        owner = self.new_actor(promoter=True)
        investor = self.new_actor(available_cents=10_000)
        oid = self.create_opportunity(owner, publish=True)["id"]
        response = self.commit(investor, oid, 5_000)
        cid = response.json()["commitment"]["id"]
        self.migrate("downgrade", "6f285a8c33c6")
        self.assertNotIn(
            "completed_at",
            {c["name"] for c in inspect(self.isolated).get_columns("commitments")},
        )
        self.migrate("upgrade", "head")
        with self.Session() as db:
            stored = db.get(Commitment, cid)
            self.assertIsNone(stored.completed_at)
            self.assertEqual(stored.amount_cents, 5_000)
            stored.completed_at = datetime.now(UTC)
            db.commit()
            stored.retired_at = datetime.now(UTC)
            with self.assertRaises(IntegrityError):
                db.commit()
            db.rollback()
        self.migrate("downgrade", "6f285a8c33c6")
        self.migrate("upgrade", "head")
        with self.Session() as db:
            self.assertEqual(db.get(Commitment, cid).amount_cents, 5_000)
            self.assertIsNone(db.get(Commitment, cid).completed_at)
