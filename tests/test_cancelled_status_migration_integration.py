"""Migració de l'estat `cancelled` de les oportunitats (US06.2).

La reversió no pot convertir les cancel·lacions en un altre estat: si n'hi ha,
es rebutja i la base de dades queda exactament com estava.
"""
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text

from app.database import engine

REVISION = "8e4167891efa"
PREVIOUS_REVISION = "d032114e0c6f"
STATUS_CHECKS = {
    "ck_opportunities_public_status_requires_date_published",
    "ck_opportunities_closed_status_matches_date_closed",
}


class CancelledStatusMigrationTest(unittest.TestCase):
    def setUp(self):
        self.database = "cancelled_status_migration_test_" + uuid4().hex
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            connection.execute(text(f'CREATE DATABASE "{self.database}"'))
        self.isolated = create_engine(engine.url.set(database=self.database))
        self.addCleanup(self.drop_database)
        self.config = Config("/app/alembic.ini")
        self.migrate(command.upgrade, REVISION)
        self.promoter_id = self.insert_promoter()

    def drop_database(self):
        self.isolated.dispose()
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            connection.execute(text(f'DROP DATABASE "{self.database}" WITH (FORCE)'))

    def migrate(self, operation, revision: str) -> None:
        with self.isolated.begin() as connection:
            self.config.attributes["connection"] = connection
            operation(self.config, revision)

    def insert_promoter(self) -> int:
        with self.isolated.begin() as connection:
            user_id = connection.scalar(
                text(
                    "INSERT INTO users (email, hashed_password) "
                    "VALUES (:email, :password) RETURNING id"
                ),
                {"email": f"{uuid4().hex}@example.com", "password": "x" * 60},
            )
            connection.execute(
                text("INSERT INTO promoting_entities (user_id, legal_name) VALUES (:id, 'P SL')"),
                {"id": user_id},
            )
            connection.execute(
                text(
                    "INSERT INTO wallets (user_id, available_cents, committed_cents) "
                    "VALUES (:id, 20000, 10000)"
                ),
                {"id": user_id},
            )
        return user_id

    def insert_opportunity(self, status: str, committed_cents: int = 0) -> int:
        with self.isolated.begin() as connection:
            return connection.scalar(
                text(
                    """
                    INSERT INTO opportunities (
                        user_id, type, status, title, description, location,
                        target_amount_cents, committed_cents, minimum_contribution_cents,
                        deadline, date_published
                    ) VALUES (
                        :user_id, 'real_estate', :status, 'Pis', 'Descripció.', 'Girona',
                        100000, :committed, 5000, now() + interval '30 days',
                        CASE WHEN :public THEN now() END
                    ) RETURNING id
                    """
                ),
                {
                    "user_id": self.promoter_id,
                    "status": status,
                    "committed": committed_cents,
                    "public": status in ("published", "closed"),
                },
            )

    def insert_commitment(self, opportunity_id: int, amount_cents: int) -> None:
        with self.isolated.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO commitments (user_id, opportunity_id, amount_cents, is_initial) "
                    "VALUES (:user_id, :opportunity_id, :amount, true)"
                ),
                {
                    "user_id": self.promoter_id,
                    "opportunity_id": opportunity_id,
                    "amount": amount_cents,
                },
            )

    def status_labels(self) -> list[str]:
        with self.isolated.connect() as connection:
            return list(
                connection.scalars(
                    text("SELECT unnest(enum_range(NULL::opportunity_status))::text")
                )
            )

    def current_revision(self) -> str:
        with self.isolated.connect() as connection:
            return connection.scalar(text("SELECT version_num FROM alembic_version"))

    def opportunity(self, opportunity_id: int) -> tuple:
        with self.isolated.connect() as connection:
            return tuple(
                connection.execute(
                    text(
                        "SELECT status::text, committed_cents FROM opportunities WHERE id = :id"
                    ),
                    {"id": opportunity_id},
                ).one()
            )

    def commitments(self, opportunity_id: int) -> list[tuple]:
        with self.isolated.connect() as connection:
            return [
                tuple(row)
                for row in connection.execute(
                    text(
                        "SELECT amount_cents, is_initial, retired_at FROM commitments "
                        "WHERE opportunity_id = :id ORDER BY id"
                    ),
                    {"id": opportunity_id},
                )
            ]

    def test_without_cancellations_it_reverts_and_can_be_applied_again(self):
        published = self.insert_opportunity("published", committed_cents=10_000)
        self.insert_commitment(published, 10_000)
        draft = self.insert_opportunity("draft")

        self.migrate(command.downgrade, PREVIOUS_REVISION)

        self.assertEqual(self.current_revision(), PREVIOUS_REVISION)
        self.assertEqual(self.status_labels(), ["draft", "published", "rejected", "closed"])
        checks = {c["name"] for c in inspect(self.isolated).get_check_constraints("opportunities")}
        self.assertLessEqual(STATUS_CHECKS, checks)
        # Les oportunitats existents conserven estat, capital i compromisos.
        self.assertEqual(self.opportunity(published), ("published", 10_000))
        self.assertEqual(self.opportunity(draft), ("draft", 0))
        self.assertEqual(self.commitments(published), [(10_000, True, None)])

        self.migrate(command.upgrade, REVISION)

        self.assertEqual(self.current_revision(), REVISION)
        self.assertEqual(self.status_labels()[-1], "cancelled")

    def test_downgrade_waits_for_a_concurrent_cancellation(self):
        opportunity_id = self.insert_opportunity("published")
        waiting_for_writer = text("""
            SELECT EXISTS (
                SELECT 1 FROM pg_locks
                WHERE relation = 'opportunities'::regclass
                  AND mode = 'AccessExclusiveLock' AND NOT granted
                  AND pg_backend_pid() = ANY(pg_blocking_pids(pid))
            )
        """)
        with ThreadPoolExecutor(max_workers=1) as pool:
            with self.isolated.begin() as writer:
                writer.execute(
                    text("UPDATE opportunities SET status = 'cancelled' WHERE id = :id"),
                    {"id": opportunity_id},
                )
                downgrade = pool.submit(self.migrate, command.downgrade, PREVIOUS_REVISION)
                # Observem el bloqueig real abans de confirmar la cancel·lació.
                deadline = time.monotonic() + 10
                while not writer.scalar(waiting_for_writer):
                    if downgrade.done() or time.monotonic() >= deadline:
                        self.fail("La migració no ha esperat la cancel·lació en curs")
                    time.sleep(0.02)

            with self.assertRaisesRegex(RuntimeError, "cancelled"):
                downgrade.result(timeout=10)

        self.assertEqual(self.current_revision(), REVISION)
        self.assertEqual(self.opportunity(opportunity_id), ("cancelled", 0))

    def test_with_a_cancellation_the_downgrade_is_rejected_and_nothing_changes(self):
        cancelled = self.insert_opportunity("cancelled")
        # Un compromís ja retornat per la cancel·lació.
        self.insert_commitment(cancelled, 10_000)
        with self.isolated.begin() as connection:
            connection.execute(
                text("UPDATE commitments SET retired_at = now() WHERE opportunity_id = :id"),
                {"id": cancelled},
            )
        before = (self.opportunity(cancelled), self.commitments(cancelled))

        with self.assertRaisesRegex(RuntimeError, "cancelled"):
            self.migrate(command.downgrade, PREVIOUS_REVISION)

        self.assertEqual(self.current_revision(), REVISION)
        self.assertIn("cancelled", self.status_labels())
        self.assertEqual((self.opportunity(cancelled), self.commitments(cancelled)), before)
        self.assertEqual(self.opportunity(cancelled), ("cancelled", 0))


if __name__ == "__main__":
    unittest.main()
