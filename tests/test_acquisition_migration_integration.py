"""La migració preserva les oportunitats i pot desfer-se sense tocar altres dades."""

from datetime import UTC, datetime

from alembic import command
from alembic.config import Config
from sqlalchemy import inspect, text

from tests.integration_support import IntegrationTestCase


class AcquisitionMigrationTest(IntegrationTestCase):
    def migrate(self, direction, revision):
        config = Config("/app/alembic.ini")
        with self.isolated.begin() as connection:
            config.attributes["connection"] = connection
            getattr(command, direction)(config, revision)

    def test_existing_rows_default_to_pending_and_timestamp_round_trips(self):
        owner = self.new_actor(promoter=True)
        oid = self.create_opportunity(owner, publish=True)["id"]
        self.migrate("downgrade", "8a2f4c6e1b90")
        self.assertNotIn(
            "acquisition_completed_at",
            {c["name"] for c in inspect(self.isolated).get_columns("opportunities")},
        )
        self.migrate("upgrade", "head")
        with self.isolated.begin() as connection:
            self.assertIsNone(
                connection.scalar(
                    text(
                        "SELECT acquisition_completed_at FROM opportunities WHERE id=:id"
                    ),
                    {"id": oid},
                )
            )
            completed = datetime.now(UTC)
            connection.execute(
                text(
                    "UPDATE opportunities SET acquisition_completed_at=:completed WHERE id=:id"
                ),
                {"completed": completed, "id": oid},
            )
        with self.isolated.connect() as connection:
            self.assertEqual(
                connection.scalar(
                    text(
                        "SELECT acquisition_completed_at FROM opportunities WHERE id=:id"
                    ),
                    {"id": oid},
                ),
                completed,
            )
        self.migrate("downgrade", "8a2f4c6e1b90")
        self.migrate("upgrade", "head")
        with self.isolated.connect() as connection:
            self.assertEqual(
                connection.scalar(
                    text("SELECT count(*) FROM opportunities WHERE id=:id"), {"id": oid}
                ),
                1,
            )
