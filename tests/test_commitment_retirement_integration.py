"""Retirar un compromís abans del tancament de l'oportunitat (US03.2).

Tot l'estat neix de les rutes reals (registre, ingrés signat, creació i compromís);
només la publicació i els canvis d'estat de l'oportunitat es fan per ORM.
"""
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from integration_support import (
    COMMITMENT_NOT_AVAILABLE,
    NO_INVESTMENTS,
    THREAD_TIMEOUT,
    UNAUTHORIZED,
    Actor,
    IntegrationTestCase,
)

from app.database import engine
from app.main import app
from app.models.commitment import Commitment
from app.models.opportunity import Opportunity, OpportunityStatus

COMMITMENT_NOT_FOUND = {"detail": "Commitment not found"}
ALREADY_RETIRED = {"detail": "Commitment already retired"}
INITIAL_NOT_RETIRABLE = {"detail": "Initial contribution cannot be retired"}
NOT_RETIRABLE = {"detail": "Commitment can no longer be retired"}
# Migració que afegeix `is_initial` i `retired_at`, i la seva predecessora.
RETIREMENT_REVISION = "d032114e0c6f"
PREVIOUS_REVISION = "24ca1e48a929"


class RetirementTestCase(IntegrationTestCase):
    database_prefix = "commitment_retirement_integration_test_"

    def setUp(self):
        super().setUp()
        self.promoter = self.new_actor(promoter=True)

    @staticmethod
    def retire(actor: Actor | None, opportunity_id, commitment_id, client=None):
        if client is None:
            client = actor.client
        headers = actor.headers if actor else {}
        return client.post(
            f"/api/opportunities/{opportunity_id}/commitments/{commitment_id}/retire",
            headers=headers,
        )

    def commit_ok(self, actor: Actor, opportunity_id: int, amount_cents: int) -> int:
        response = self.commit(actor, opportunity_id, amount_cents)
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()["commitment"]["id"]

    def my_commitments(self, actor: Actor) -> dict:
        response = actor.client.get("/api/me/commitments")
        self.assertEqual(response.status_code, 200)
        return response.json()

    def can_retire(self, actor: Actor) -> dict[int, bool]:
        return {
            item["id"]: item["can_retire"]
            for item in self.my_commitments(actor)["commitments"]
        }

    def stored(self, commitment_id: int) -> Commitment:
        (commitment,) = self.commitments(id=commitment_id)
        return commitment

    def update_opportunity(self, opportunity_id: int, **changes) -> None:
        with self.Session() as db:
            opportunity = db.get(Opportunity, opportunity_id)
            for name, value in changes.items():
                setattr(opportunity, name, value)
            db.commit()

    def assert_nothing_changed(
        self, actor: Actor, opportunity_id: int, commitment_id: int, balances, committed
    ):
        self.assertEqual(self.balances(actor.id), balances)
        self.assertEqual(self.opportunity_committed(opportunity_id), committed)
        self.assertIsNone(self.stored(commitment_id).retired_at)


class RetireCommitmentTest(RetirementTestCase):
    def test_retires_the_commitment_and_returns_the_updated_figures(self):
        opportunity_id = self.create_opportunity(self.promoter, publish=True)["id"]
        investor = self.new_actor(available_cents=60_000)
        commitment_id = self.commit_ok(investor, opportunity_id, 40_000)
        created = self.stored(commitment_id)
        before = datetime.now(UTC)

        response = self.retire(investor, opportunity_id, commitment_id)

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers["cache-control"], "no-store")
        body = response.json()
        retired_at = datetime.fromisoformat(body["commitment"].pop("retired_at"))
        self.assertGreaterEqual(retired_at, before)
        created_at = datetime.fromisoformat(body["commitment"].pop("created_at"))
        self.assertEqual(created_at, created.created_at)
        self.assertEqual(
            body,
            {
                "commitment": {
                    "id": commitment_id,
                    "opportunity_id": opportunity_id,
                    "amount_cents": 40_000,
                    "estimated_equity": None,
                },
                "opportunity": {
                    "id": opportunity_id,
                    "target_amount_cents": 100_000,
                    "committed_cents": 0,
                },
                "wallet": {"available_cents": 60_000, "committed_cents": 0, "currency": "eur"},
            },
        )
        # Persistit: saldo, capital i compromís, que es conserva marcat com a retirat.
        self.assertEqual(self.balances(investor.id), (60_000, 0))
        self.assertEqual(self.opportunity_committed(opportunity_id), 0)
        stored = self.stored(commitment_id)
        self.assertEqual(stored.retired_at, retired_at)
        self.assertEqual(stored.amount_cents, 40_000)

    def test_a_retired_commitment_disappears_from_every_view(self):
        opportunity_id = self.create_opportunity(self.promoter, publish=True)["id"]
        investor = self.new_actor(available_cents=60_000)
        commitment_id = self.commit_ok(investor, opportunity_id, 40_000)

        self.assertEqual(self.retire(investor, opportunity_id, commitment_id).status_code, 200)

        self.assertEqual(
            self.my_commitments(investor),
            {
                "summary": {
                    "total_committed_cents": 0,
                    "commitments_count": 0,
                    "in_funding_count": 0,
                    **NO_INVESTMENTS,
                },
                "commitments": [],
                "investments": [],
            },
        )
        detail = self.anonymous.get(f"/api/opportunities/{opportunity_id}").json()
        self.assertEqual(detail["committed_cents"], 0)
        (item,) = self.promoter.client.get("/api/me/opportunities").json()["opportunities"]
        self.assertEqual((item["committed_cents"], item["investors_count"]), (0, 0))
        wallet = investor.client.get("/api/me/wallet").json()
        self.assertEqual(
            wallet, {"available_cents": 60_000, "committed_cents": 0, "currency": "eur"}
        )

    def test_the_released_capital_can_be_committed_again(self):
        opportunity_id = self.create_opportunity(self.promoter, publish=True)["id"]
        first = self.new_actor(available_cents=100_000)
        second = self.new_actor(available_cents=100_000)
        commitment_id = self.commit_ok(first, opportunity_id, 60_000)
        # Falten 40.000: 50.000 no hi caben fins que el primer inversor es retira.
        self.assertEqual(self.commit(second, opportunity_id, 50_000).status_code, 409)

        self.assertEqual(self.retire(first, opportunity_id, commitment_id).status_code, 200)

        self.assertEqual(self.commit(second, opportunity_id, 50_000).status_code, 201)
        self.assertEqual(self.opportunity_committed(opportunity_id), 50_000)

    def test_only_the_chosen_commitment_of_several_in_the_same_opportunity_is_retired(self):
        opportunity_id = self.create_opportunity(self.promoter, publish=True)["id"]
        investor = self.new_actor(available_cents=50_000)
        first = self.commit_ok(investor, opportunity_id, 10_000)
        second = self.commit_ok(investor, opportunity_id, 20_000)
        third = self.commit_ok(investor, opportunity_id, 5_000)
        self.assertEqual(self.balances(investor.id), (15_000, 35_000))

        response = self.retire(investor, opportunity_id, second)

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(
            response.json()["wallet"],
            {"available_cents": 35_000, "committed_cents": 15_000, "currency": "eur"},
        )
        self.assertEqual(self.opportunity_committed(opportunity_id), 15_000)
        self.assertEqual(
            [(c.id, c.retired_at is None) for c in self.commitments(opportunity_id=opportunity_id)],
            [(first, True), (second, False), (third, True)],
        )
        mine = self.my_commitments(investor)
        self.assertEqual([item["id"] for item in mine["commitments"]], [third, first])
        self.assertEqual(mine["summary"]["total_committed_cents"], 15_000)

        # Les altres es poden retirar després, una a una.
        self.assertEqual(self.retire(investor, opportunity_id, first).status_code, 200)
        self.assertEqual(self.retire(investor, opportunity_id, third).status_code, 200)
        self.assertEqual(self.balances(investor.id), (50_000, 0))
        self.assertEqual(self.opportunity_committed(opportunity_id), 0)

    def test_my_investments_shows_which_commitments_can_be_retired(self):
        investor = self.new_actor(available_cents=100_000)
        in_funding = self.create_opportunity(self.promoter, publish=True)["id"]
        to_close = self.create_opportunity(self.promoter, publish=True)["id"]
        open_commitment = self.commit_ok(investor, in_funding, 10_000)
        closed_commitment = self.commit_ok(investor, to_close, 10_000)

        self.update_opportunity(
            to_close, status=OpportunityStatus.CLOSED, date_closed=datetime.now(UTC)
        )

        self.assertEqual(
            self.can_retire(investor), {open_commitment: True, closed_commitment: False}
        )


class RetirementRulesTest(RetirementTestCase):
    def test_commitments_cannot_be_retired_once_out_of_funding(self):
        out_of_funding = {
            "deadline passed": {"deadline": datetime.now(UTC) - timedelta(minutes=1)},
            "closed early": {
                "status": OpportunityStatus.CLOSED,
                "date_closed": datetime.now(UTC),
            },
            # Un altre inversor completa l'objectiu.
            "target reached": None,
        }
        for reason, changes in out_of_funding.items():
            with self.subTest(reason=reason):
                opportunity_id = self.create_opportunity(self.promoter, publish=True)["id"]
                investor = self.new_actor(available_cents=50_000)
                commitment_id = self.commit_ok(investor, opportunity_id, 40_000)
                if changes is None:
                    other = self.new_actor(available_cents=60_000)
                    self.commit_ok(other, opportunity_id, 60_000)
                else:
                    self.update_opportunity(opportunity_id, **changes)
                committed = self.opportunity_committed(opportunity_id)

                response = self.retire(investor, opportunity_id, commitment_id)

                self.assertEqual((response.status_code, response.json()), (409, NOT_RETIRABLE))
                self.assert_nothing_changed(
                    investor, opportunity_id, commitment_id, (10_000, 40_000), committed
                )
                self.assertEqual(self.can_retire(investor), {commitment_id: False})

    def test_the_initial_contribution_of_the_promoter_cannot_be_retired(self):
        self.deposit(self.promoter.id, 20_000)
        opportunity_id = self.create_opportunity(
            self.promoter, initial_contribution_cents=10_000
        )["id"]
        (initial,) = self.commitments(opportunity_id=opportunity_id)
        self.assertTrue(initial.is_initial)
        # Mentre està pendent de revisió tampoc es pot retirar.
        self.assertEqual(self.can_retire(self.promoter), {initial.id: False})
        self.publish(opportunity_id)
        # Una aportació posterior de la mateixa entitat sí que es pot retirar.
        later = self.commit_ok(self.promoter, opportunity_id, 5_000)
        self.assertFalse(self.stored(later).is_initial)
        self.assertEqual(self.can_retire(self.promoter), {initial.id: False, later: True})

        response = self.retire(self.promoter, opportunity_id, initial.id)

        self.assertEqual((response.status_code, response.json()), (409, INITIAL_NOT_RETIRABLE))
        self.assert_nothing_changed(
            self.promoter, opportunity_id, initial.id, (5_000, 15_000), 15_000
        )
        self.assertEqual(self.retire(self.promoter, opportunity_id, later).status_code, 200)
        self.assertEqual(self.balances(self.promoter.id), (10_000, 10_000))
        self.assertEqual(self.opportunity_committed(opportunity_id), 10_000)

    def test_a_commitment_retired_twice_is_credited_once(self):
        opportunity_id = self.create_opportunity(self.promoter, publish=True)["id"]
        investor = self.new_actor(available_cents=60_000)
        commitment_id = self.commit_ok(investor, opportunity_id, 40_000)
        self.assertEqual(self.retire(investor, opportunity_id, commitment_id).status_code, 200)
        retired_at = self.stored(commitment_id).retired_at

        again = self.retire(investor, opportunity_id, commitment_id)

        self.assertEqual((again.status_code, again.json()), (409, ALREADY_RETIRED))
        self.assertEqual(self.balances(investor.id), (60_000, 0))
        self.assertEqual(self.opportunity_committed(opportunity_id), 0)
        self.assertEqual(self.stored(commitment_id).retired_at, retired_at)


class RetirementAuthorizationTest(RetirementTestCase):
    def setUp(self):
        super().setUp()
        self.opportunity_id = self.create_opportunity(self.promoter, publish=True)["id"]
        self.investor = self.new_actor(available_cents=60_000)
        self.commitment_id = self.commit_ok(self.investor, self.opportunity_id, 40_000)

    def assert_untouched(self):
        self.assert_nothing_changed(
            self.investor, self.opportunity_id, self.commitment_id, (20_000, 40_000), 40_000
        )

    def test_requires_a_session(self):
        response = self.retire(None, self.opportunity_id, self.commitment_id, self.new_client())

        self.assertEqual((response.status_code, response.json()), (401, UNAUTHORIZED))
        self.assert_untouched()

    def test_an_expired_session_cannot_retire(self):
        self.expire_session(self.investor.token)

        response = self.retire(self.investor, self.opportunity_id, self.commitment_id)

        self.assertEqual((response.status_code, response.json()), (401, UNAUTHORIZED))
        self.assert_untouched()

    def test_the_commitment_of_another_user_is_not_found(self):
        stranger = self.new_actor(available_cents=60_000)

        response = self.retire(stranger, self.opportunity_id, self.commitment_id)

        # No es revela que el compromís existeix.
        self.assertEqual((response.status_code, response.json()), (404, COMMITMENT_NOT_FOUND))
        self.assert_untouched()
        self.assertEqual(self.balances(stranger.id), (60_000, 0))

    def test_a_commitment_of_another_opportunity_is_not_found(self):
        other_opportunity = self.create_opportunity(self.promoter, publish=True)["id"]

        response = self.retire(self.investor, other_opportunity, self.commitment_id)

        self.assertEqual((response.status_code, response.json()), (404, COMMITMENT_NOT_FOUND))
        self.assert_untouched()
        self.assertEqual(self.opportunity_committed(other_opportunity), 0)

    def test_unknown_commitments_and_opportunities_are_not_found(self):
        unknown_commitment = self.retire(self.investor, self.opportunity_id, 999_999_999)
        unknown_opportunity = self.retire(self.investor, 999_999_999, self.commitment_id)

        self.assertEqual(
            (unknown_commitment.status_code, unknown_commitment.json()),
            (404, COMMITMENT_NOT_FOUND),
        )
        self.assertEqual(
            (unknown_opportunity.status_code, unknown_opportunity.json()),
            (404, COMMITMENT_NOT_AVAILABLE),
        )
        self.assert_untouched()

    def test_invalid_identifiers_are_rejected(self):
        invalid = (("abc", self.commitment_id), (self.opportunity_id, "1.5"))
        for opportunity_id, commitment_id in invalid:
            with self.subTest(opportunity_id=opportunity_id, commitment_id=commitment_id):
                response = self.retire(self.investor, opportunity_id, commitment_id)
                self.assertEqual(response.status_code, 422)
        self.assert_untouched()


class RetirementAtomicityTest(RetirementTestCase):
    def fail_on_commit_when_retiring(self, commitment_id: int) -> None:
        """Fa fallar PostgreSQL en confirmar la retirada d'aquest compromís.

        És un disparador diferit: s'executa al COMMIT, quan el saldo, el capital
        de l'oportunitat i el compromís ja s'han actualitzat a la transacció.
        """
        name = f"fail_retirement_{commitment_id}"
        with self.isolated.begin() as connection:
            connection.execute(text(f"""
                CREATE FUNCTION {name}() RETURNS trigger LANGUAGE plpgsql AS $$
                BEGIN RAISE EXCEPTION 'simulated failure while committing'; END $$
            """))
            connection.execute(text(f"""
                CREATE CONSTRAINT TRIGGER {name} AFTER UPDATE ON commitments
                DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
                WHEN (NEW.id = {commitment_id} AND NEW.retired_at IS NOT NULL)
                EXECUTE FUNCTION {name}()
            """))

        def drop():
            with self.isolated.begin() as connection:
                connection.execute(text(f"DROP TRIGGER {name} ON commitments"))
                connection.execute(text(f"DROP FUNCTION {name}()"))

        self.addCleanup(drop)

    def test_a_failure_while_committing_rolls_back_every_change(self):
        opportunity_id = self.create_opportunity(self.promoter, publish=True)["id"]
        investor = self.new_actor(available_cents=60_000)
        commitment_id = self.commit_ok(investor, opportunity_id, 40_000)
        self.fail_on_commit_when_retiring(commitment_id)
        # Com en producció: l'error inesperat arriba al client com a 500.
        client = TestClient(app, base_url="https://testserver", raise_server_exceptions=False)

        response = self.retire(investor, opportunity_id, commitment_id, client)

        self.assertEqual(response.status_code, 500)
        self.assert_nothing_changed(
            investor, opportunity_id, commitment_id, (20_000, 40_000), 40_000
        )
        self.assertEqual(self.can_retire(investor), {commitment_id: True})


class RetirementConcurrencyTest(RetirementTestCase):
    def test_simultaneous_retirements_of_the_same_commitment_credit_once(self):
        opportunity_id = self.create_opportunity(self.promoter, publish=True)["id"]
        investor = self.new_actor(available_cents=60_000)
        commitment_id = self.commit_ok(investor, opportunity_id, 40_000)

        responses = self.simultaneous(
            [
                lambda client: self.retire(investor, opportunity_id, commitment_id, client)
                for _ in range(6)
            ],
            queued_behind_wallet_of=investor.id,
        )

        codes = sorted(response.status_code for response in responses)
        self.assertEqual(codes, [200] + [409] * 5)
        for response in responses:
            if response.status_code == 409:
                self.assertEqual(response.json(), ALREADY_RETIRED)
        self.assertEqual(self.balances(investor.id), (60_000, 0))
        self.assertEqual(self.opportunity_committed(opportunity_id), 0)

    def test_a_retirement_waiting_for_the_lock_past_the_deadline_is_rejected(self):
        opportunity_id = self.create_opportunity(self.promoter, publish=True)["id"]
        investor = self.new_actor(available_cents=60_000)
        commitment_id = self.commit_ok(investor, opportunity_id, 40_000)
        # Prou marge perquè la petició arribi al bloqueig abans que venci.
        deadline = datetime.now(UTC) + timedelta(seconds=3)
        self.update_opportunity(opportunity_id, deadline=deadline)

        with ThreadPoolExecutor(max_workers=1) as pool:
            # Una altra transacció reté l'oportunitat, com una operació que encara no ha acabat.
            with self.isolated.connect() as connection:
                connection.execute(
                    text("SELECT id FROM opportunities WHERE id = :id FOR UPDATE"),
                    {"id": opportunity_id},
                )
                pending = pool.submit(
                    self.retire, investor, opportunity_id, commitment_id, self.new_client()
                )
                self.wait_until_blocked(1)
                # La petició ha arribat abans del termini i hi segueix esperant quan venç.
                self.assertLess(datetime.now(UTC), deadline)
                while datetime.now(UTC) <= deadline:
                    time.sleep(0.05)
                self.assertFalse(pending.done())
                connection.rollback()
            response = pending.result(timeout=THREAD_TIMEOUT)

        # Es valida amb l'hora de després d'obtenir els bloquejos, no la d'arribada.
        self.assertEqual((response.status_code, response.json()), (409, NOT_RETIRABLE))
        self.assert_nothing_changed(
            investor, opportunity_id, commitment_id, (20_000, 40_000), 40_000
        )


class InitialContributionBackfillTest(unittest.TestCase):
    """La migració marca com a inicials les aportacions que ja existien."""

    def setUp(self):
        database = "commitment_backfill_test_" + uuid4().hex
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            connection.execute(text(f'CREATE DATABASE "{database}"'))
        self.isolated = create_engine(engine.url.set(database=database))

        def drop():
            self.isolated.dispose()
            with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
                connection.execute(text(f'DROP DATABASE "{database}" WITH (FORCE)'))

        self.addCleanup(drop)
        self.config = Config("/app/alembic.ini")

    def migrate(self, operation, revision: str) -> None:
        with self.isolated.begin() as connection:
            self.config.attributes["connection"] = connection
            operation(self.config, revision)

    @staticmethod
    def insert_opportunity(connection) -> tuple[int, int, int]:
        """Una entitat promotora, un inversor i una oportunitat publicada, per SQL."""
        promoter, investor = (
            connection.scalar(
                text(
                    "INSERT INTO users (email, hashed_password) "
                    "VALUES (:email, :password) RETURNING id"
                ),
                {"email": f"{uuid4().hex}@example.com", "password": "x" * 60},
            )
            for _ in range(2)
        )
        connection.execute(
            text("INSERT INTO promoting_entities (user_id, legal_name) VALUES (:id, 'SL')"),
            {"id": promoter},
        )
        opportunity = connection.scalar(
            text(
                "INSERT INTO opportunities (user_id, type, status, title, description, "
                "location, target_amount_cents, committed_cents, deadline, date_published) "
                "VALUES (:promoter, 'real_estate', 'published', 'T', 'D', 'Girona', "
                "100000, 30000, now() + interval '30 days', now()) RETURNING id"
            ),
            {"promoter": promoter},
        )
        return promoter, investor, opportunity

    def test_only_the_commitment_created_with_the_opportunity_by_its_promoter_is_initial(self):
        self.migrate(command.upgrade, PREVIOUS_REVISION)
        # Oportunitat i aportació inicial a la mateixa transacció, com fa la ruta.
        with self.isolated.begin() as connection:
            promoter, investor, opportunity = self.insert_opportunity(connection)
            insert_commitment = text(
                "INSERT INTO commitments (user_id, opportunity_id, amount_cents, created_at) "
                "VALUES (:user, :opportunity, 10000, now() + :delay * interval '1 second') "
                "RETURNING id"
            )
            values = {"opportunity": opportunity}
            initial = connection.scalar(insert_commitment, {**values, "user": promoter, "delay": 0})
            # Aportacions posteriors: la mateixa entitat i un inversor.
            later = connection.scalar(insert_commitment, {**values, "user": promoter, "delay": 60})
            other = connection.scalar(insert_commitment, {**values, "user": investor, "delay": 0})

        self.migrate(command.upgrade, RETIREMENT_REVISION)

        with self.isolated.connect() as connection:
            rows = dict(
                connection.execute(
                    text("SELECT id, is_initial FROM commitments WHERE retired_at IS NULL")
                ).all()
            )
        self.assertEqual(rows, {initial: True, later: False, other: False})

    def test_downgrade_refuses_to_reactivate_retired_commitments(self):
        self.migrate(command.upgrade, RETIREMENT_REVISION)
        with self.isolated.begin() as connection:
            _, investor, opportunity = self.insert_opportunity(connection)
            connection.execute(
                text(
                    "INSERT INTO commitments (user_id, opportunity_id, amount_cents, retired_at) "
                    "VALUES (:user, :opportunity, 10000, now())"
                ),
                {"user": investor, "opportunity": opportunity},
            )

        with self.assertRaisesRegex(RuntimeError, "1 retired commitments"):
            self.migrate(command.downgrade, PREVIOUS_REVISION)

        with self.isolated.connect() as connection:
            self.assertEqual(
                connection.scalar(text("SELECT count(*) FROM commitments")), 1
            )

if __name__ == "__main__":
    unittest.main()
