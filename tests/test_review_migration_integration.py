"""Migració de la revisió d'oportunitats (US07.1): versió, decisió i reversibilitat."""
from datetime import UTC, datetime

from alembic import command
from alembic.config import Config
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from app import moderators
from app.models.opportunity import Opportunity
from tests.integration_support import IntegrationTestCase

REVISION = "36a941beb76a"
PREVIOUS_REVISION = "460968064549"
REVIEW_COLUMNS = {"version", "reviewed_by_id", "reviewed_at"}


class ReviewMigrationCase(IntegrationTestCase):
    def migrate(self, direction: str, revision: str) -> None:
        config = Config("/app/alembic.ini")
        with self.isolated.begin() as connection:
            config.attributes["connection"] = connection
            getattr(command, direction)(config, revision)

    def columns(self) -> set[str]:
        return {column["name"] for column in inspect(self.isolated).get_columns("opportunities")}

    def statuses(self) -> dict[int, str]:
        with self.isolated.connect() as connection:
            return dict(connection.execute(text("SELECT id, status FROM opportunities")).all())


class ReviewMigrationTest(ReviewMigrationCase):
    def test_existing_opportunities_start_at_version_1_and_the_downgrade_keeps_their_status(self):
        promoter = self.new_actor(promoter=True)
        moderator = self.new_actor()
        with self.Session() as db:
            moderators.set_moderator(db, moderator.email, True)
            db.commit()
        pending = self.create_opportunity(promoter)["id"]
        approved = self.create_opportunity(promoter)["id"]
        response = moderator.client.post(
            f"/api/moderation/opportunities/{approved}/approve", json={"version": 1}
        )
        self.assertEqual(response.status_code, 200, response.text)
        before = self.statuses()

        # Revertir perd la versió i qui va decidir, però no l'estat de cap oportunitat.
        self.migrate("downgrade", PREVIOUS_REVISION)
        self.assertEqual(self.columns() & REVIEW_COLUMNS, set())
        self.assertEqual(self.statuses(), before)

        self.migrate("upgrade", REVISION)
        self.assertLessEqual(REVIEW_COLUMNS, self.columns())
        with self.Session() as db:
            for opportunity_id in (pending, approved):
                stored = db.get(Opportunity, opportunity_id)
                self.assertEqual(
                    (stored.version, stored.reviewed_by_id, stored.reviewed_at), (1, None, None)
                )

    def test_the_constraints_reject_an_invalid_version_or_a_reviewer_without_date(self):
        promoter = self.new_actor(promoter=True)
        reviewer = self.new_actor()
        opportunity_id = self.create_opportunity(promoter)["id"]
        for changes in ({"version": 0}, {"reviewed_by_id": reviewer.id, "reviewed_at": None}):
            with self.subTest(changes=changes), self.Session() as db:
                stored = db.get(Opportunity, opportunity_id)
                for name, value in changes.items():
                    setattr(stored, name, value)
                with self.assertRaises(IntegrityError):
                    db.commit()
                db.rollback()
        with self.Session() as db:
            stored = db.get(Opportunity, opportunity_id)
            stored.reviewed_by_id, stored.reviewed_at = reviewer.id, datetime.now(UTC)
            db.commit()
