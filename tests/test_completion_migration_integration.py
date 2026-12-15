"""Migració de completed_at: preservació, restricció i reversibilitat."""

from datetime import UTC, datetime
from alembic import command
from alembic.config import Config
from sqlalchemy import inspect
from sqlalchemy.exc import IntegrityError
from app.core.acquisitions import complete_acquisition
from app.models.opportunity import Opportunity
from app.models.commitment import Commitment
from tests.integration_support import IntegrationTestCase


class CompletionMigrationCase(IntegrationTestCase):
    def migrate(self, direction, revision):
        config = Config("/app/alembic.ini")
        with self.isolated.begin() as connection:
            config.attributes["connection"] = connection
            getattr(command, direction)(config, revision)


class CompletionMigrationTest(CompletionMigrationCase):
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


class CompletedInvestmentDowngradeTest(CompletionMigrationCase):
    def test_downgrade_preserves_a_completed_investment_and_its_wallet(self):
        owner = self.new_actor(promoter=True)
        investor = self.new_actor(available_cents=100_000)
        oid = self.create_opportunity(owner, publish=True)["id"]
        response = self.commit(investor, oid, 100_000)
        self.assertEqual(response.status_code, 201, response.text)
        cid = response.json()["commitment"]["id"]
        with self.Session() as db:
            opportunity, _ = complete_acquisition(db, oid)
            completed_at = opportunity.acquisition_completed_at
            db.commit()

        with self.assertRaisesRegex(RuntimeError, "completed investments"):
            self.migrate("downgrade", "6f285a8c33c6")

        self.assertEqual(self.balances(investor.id), (0, 0))
        with self.Session() as db:
            self.assertEqual(db.get(Commitment, cid).completed_at, completed_at)
            self.assertEqual(db.get(Opportunity, oid).acquisition_completed_at, completed_at)
