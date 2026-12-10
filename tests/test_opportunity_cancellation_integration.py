"""Cancel·lar una oportunitat pròpia i retornar els imports a l'entitat (US06.2).

Comparteix amb l'edició les condicions per gestionar l'oportunitat: l'estat
neix de les rutes reals i només la publicació i els canvis d'estat es fan per ORM.
"""
import unittest
from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient
from sqlalchemy import text

from integration_support import PNG_IMAGE, UNAUTHORIZED, Actor
from test_opportunity_editing_integration import (
    NOT_FOUND,
    NOT_MANAGEABLE,
    PROMOTER_REQUIRED,
    EditingTestCase,
)

from app.main import app
from app.models.opportunity import OpportunityStatus


class CancellationTestCase(EditingTestCase):
    database_prefix = "opportunity_cancellation_integration_test_"

    @staticmethod
    def cancel(actor: Actor | None, opportunity_id, client=None):
        return (client or (actor.client if actor else None)).post(
            f"/api/opportunities/{opportunity_id}/cancel",
            headers=actor.headers if actor else {},
        )

    def cancel_ok(self, opportunity_id: int) -> dict:
        response = self.cancel(self.promoter, opportunity_id)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers["cache-control"], "no-store")
        return response.json()

    def my_ids(self) -> list[int]:
        response = self.promoter.client.get("/api/me/opportunities")
        self.assertEqual(response.status_code, 200)
        return [item["id"] for item in response.json()["opportunities"]]

    def published_projects(self) -> int:
        response = self.anonymous.get("/api/promotingentity")
        self.assertEqual(response.status_code, 200)
        (entity,) = [e for e in response.json() if e["user_id"] == self.promoter.id]
        return entity["published_projects_count"]


class CancelOpportunityTest(CancellationTestCase):
    def test_cancels_and_returns_every_contribution_of_the_promoter(self):
        self.deposit(self.promoter.id, 30_000)
        created = self.create_opportunity(
            self.promoter, publish=True, initial_contribution_cents=10_000, images=[PNG_IMAGE]
        )
        opportunity_id = created["id"]
        self.assertEqual(self.commit(self.promoter, opportunity_id, 5_000).status_code, 201)
        self.assertEqual(self.balances(self.promoter.id), (15_000, 15_000))
        published_at = self.stored(opportunity_id).date_published

        body = self.cancel_ok(opportunity_id)

        self.assertEqual(
            (body["status"], body["funding_status"], body["can_manage"]),
            ("cancelled", "cancelled", False),
        )
        self.assertEqual((body["committed_cents"], body["initial_contribution_cents"]), (0, None))
        # La inicial i la posterior tornen al disponible.
        self.assertEqual(self.balances(self.promoter.id), (30_000, 0))
        stored = self.stored(opportunity_id)
        self.assertEqual(
            (stored.status, stored.committed_cents, stored.date_published),
            (OpportunityStatus.CANCELLED, 0, published_at),
        )
        commitments = self.commitments(opportunity_id=opportunity_id)
        self.assertEqual(len(commitments), 2)
        self.assertTrue(all(c.retired_at is not None for c in commitments))
        # Totes es retiren al mateix instant, el de la cancel·lació.
        self.assertEqual(len({c.retired_at for c in commitments}), 1)

    def test_a_cancelled_opportunity_is_no_longer_public_nor_fundable(self):
        created = self.create_opportunity(self.promoter, publish=True, images=[PNG_IMAGE])
        opportunity_id = created["id"]
        image_url = f"/api/opportunities/{opportunity_id}/images/{created['images'][0]['id']}"
        self.assertIn(opportunity_id, self.catalog_ids())
        self.assertEqual(self.published_projects(), 1)

        self.cancel_ok(opportunity_id)

        self.assertNotIn(opportunity_id, self.catalog_ids())
        self.assertEqual(self.anonymous.get(f"/api/opportunities/{opportunity_id}").status_code, 404)
        self.assertEqual(self.anonymous.get(image_url).status_code, 404)
        investor = self.new_actor(available_cents=10_000)
        self.assertEqual(self.commit(investor, opportunity_id, 5_000).status_code, 404)
        self.assertEqual(self.balances(investor.id), (10_000, 0))
        # Tampoc no consta a «Mis oportunidades» ni com a projecte publicat de l'entitat.
        self.assertNotIn(opportunity_id, self.my_ids())
        self.assertEqual(self.published_projects(), 0)
        # L'entitat encara la pot consultar, ja no gestionable.
        editable = self.editable(self.promoter, opportunity_id)
        self.assertEqual((editable["status"], editable["can_manage"]), ("cancelled", False))

    def test_a_pending_review_opportunity_can_be_cancelled(self):
        self.deposit(self.promoter.id, 20_000)
        opportunity_id = self.create_opportunity(
            self.promoter, initial_contribution_cents=10_000
        )["id"]
        self.assertEqual(self.balances(self.promoter.id), (10_000, 10_000))

        body = self.cancel_ok(opportunity_id)

        self.assertEqual(body["status"], "cancelled")
        self.assertEqual(self.balances(self.promoter.id), (20_000, 0))
        self.assertNotIn(opportunity_id, self.my_ids())

    def test_without_committed_amounts_the_balance_does_not_change(self):
        self.deposit(self.promoter.id, 7_000)
        opportunity_id = self.create_opportunity(self.promoter, publish=True)["id"]

        self.cancel_ok(opportunity_id)

        self.assertEqual(self.balances(self.promoter.id), (7_000, 0))
        self.assertEqual(self.commitments(opportunity_id=opportunity_id), [])
        self.assertEqual(self.stored(opportunity_id).status, OpportunityStatus.CANCELLED)

    def test_a_second_cancellation_is_rejected_and_returns_nothing_again(self):
        self.deposit(self.promoter.id, 20_000)
        opportunity_id = self.create_opportunity(
            self.promoter, publish=True, initial_contribution_cents=10_000
        )["id"]
        self.cancel_ok(opportunity_id)
        before = self.snapshot(opportunity_id)

        response = self.cancel(self.promoter, opportunity_id)

        self.assertEqual((response.status_code, response.json()), (409, NOT_MANAGEABLE))
        self.assertEqual(self.snapshot(opportunity_id), before)
        self.assertEqual(self.balances(self.promoter.id), (20_000, 0))
        # Tampoc es pot editar.
        edit = self.edit(self.promoter, opportunity_id, {"title": "Nou"})
        self.assertEqual((edit.status_code, edit.json()), (409, NOT_MANAGEABLE))


class CancellationRulesTest(CancellationTestCase):
    def test_an_active_contribution_of_another_investor_blocks_it(self):
        opportunity_id = self.create_opportunity(self.promoter, publish=True)["id"]
        investor = self.new_actor(available_cents=10_000)
        self.assertEqual(self.commit(investor, opportunity_id, 5_000).status_code, 201)
        before = self.snapshot(opportunity_id)

        response = self.cancel(self.promoter, opportunity_id)

        self.assertEqual((response.status_code, response.json()), (409, NOT_MANAGEABLE))
        self.assertEqual(self.snapshot(opportunity_id), before)
        self.assertEqual(self.balances(investor.id), (5_000, 5_000))

    def test_a_retired_contribution_of_another_investor_does_not_block_it(self):
        self.deposit(self.promoter.id, 20_000)
        opportunity_id = self.create_opportunity(
            self.promoter, publish=True, initial_contribution_cents=10_000
        )["id"]
        investor = self.new_actor(available_cents=10_000)
        commitment = self.commit(investor, opportunity_id, 5_000).json()["commitment"]
        self.retire(investor, opportunity_id, commitment["id"])
        (retired,) = self.commitments(opportunity_id=opportunity_id, user_id=investor.id)

        self.cancel_ok(opportunity_id)

        # Només es retorna el de l'entitat; el ja retirat no s'abona dues vegades.
        self.assertEqual(self.balances(self.promoter.id), (20_000, 0))
        self.assertEqual(self.balances(investor.id), (10_000, 0))
        (still,) = self.commitments(opportunity_id=opportunity_id, user_id=investor.id)
        self.assertEqual(still.retired_at, retired.retired_at)
        self.assertEqual(self.stored(opportunity_id).committed_cents, 0)

    def test_out_of_funding_it_can_no_longer_be_cancelled(self):
        cases = {
            "expired": {"deadline": datetime.now(UTC) - timedelta(minutes=1)},
            "closed": {"status": OpportunityStatus.CLOSED, "date_closed": datetime.now(UTC)},
            "rejected": {"status": OpportunityStatus.REJECTED, "date_published": None},
        }
        for reason, changes in cases.items():
            with self.subTest(reason=reason):
                opportunity_id = self.create_opportunity(self.promoter, publish=True)["id"]
                self.update_opportunity(opportunity_id, **changes)
                before = self.snapshot(opportunity_id)

                response = self.cancel(self.promoter, opportunity_id)

                self.assertEqual((response.status_code, response.json()), (409, NOT_MANAGEABLE))
                self.assertEqual(self.snapshot(opportunity_id), before)

    def test_a_funded_opportunity_can_no_longer_be_cancelled(self):
        # Finançada només amb aportacions de l'entitat: no hi ha altres inversors.
        self.deposit(self.promoter.id, 100_000)
        opportunity_id = self.create_opportunity(
            self.promoter, publish=True, initial_contribution_cents=50_000
        )["id"]
        self.assertEqual(self.commit(self.promoter, opportunity_id, 50_000).status_code, 201)
        before = self.snapshot(opportunity_id)

        response = self.cancel(self.promoter, opportunity_id)

        self.assertEqual((response.status_code, response.json()), (409, NOT_MANAGEABLE))
        self.assertEqual(self.snapshot(opportunity_id), before)


class CancellationAuthorizationTest(CancellationTestCase):
    def setUp(self):
        super().setUp()
        self.deposit(self.promoter.id, 20_000)
        self.opportunity_id = self.create_opportunity(
            self.promoter, publish=True, initial_contribution_cents=10_000
        )["id"]
        self.before = self.snapshot(self.opportunity_id)

    def test_requires_a_session(self):
        response = self.cancel(None, self.opportunity_id, client=self.new_client())

        self.assertEqual((response.status_code, response.json()), (401, UNAUTHORIZED))
        self.assertEqual(self.snapshot(self.opportunity_id), self.before)

    def test_a_user_without_a_promoting_entity_cannot_cancel(self):
        response = self.cancel(self.new_actor(), self.opportunity_id)

        self.assertEqual((response.status_code, response.json()), (403, PROMOTER_REQUIRED))
        self.assertEqual(self.snapshot(self.opportunity_id), self.before)

    def test_opportunities_of_another_entity_are_not_found(self):
        response = self.cancel(self.new_actor(promoter=True), self.opportunity_id)

        self.assertEqual((response.status_code, response.json()), (404, NOT_FOUND))
        self.assertEqual(self.snapshot(self.opportunity_id), self.before)

    def test_unknown_opportunities_are_not_found(self):
        response = self.cancel(self.promoter, 999_999_999)

        self.assertEqual((response.status_code, response.json()), (404, NOT_FOUND))


class CancellationRollbackTest(CancellationTestCase):
    def test_a_failure_while_committing_leaves_everything_unchanged(self):
        self.deposit(self.promoter.id, 30_000)
        opportunity_id = self.create_opportunity(
            self.promoter, publish=True, initial_contribution_cents=10_000
        )["id"]
        self.assertEqual(self.commit(self.promoter, opportunity_id, 5_000).status_code, 201)
        # Disparador diferit: falla al COMMIT, quan estat, saldo i compromisos ja s'han escrit.
        name = f"fail_cancel_{opportunity_id}"
        with self.isolated.begin() as connection:
            connection.execute(text(f"""
                CREATE FUNCTION {name}() RETURNS trigger LANGUAGE plpgsql AS $$
                BEGIN RAISE EXCEPTION 'simulated failure while committing'; END $$
            """))
            connection.execute(text(f"""
                CREATE CONSTRAINT TRIGGER {name} AFTER UPDATE ON opportunities
                DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
                WHEN (NEW.id = {opportunity_id}) EXECUTE FUNCTION {name}()
            """))

        def drop():
            with self.isolated.begin() as connection:
                connection.execute(text(f"DROP TRIGGER {name} ON opportunities"))
                connection.execute(text(f"DROP FUNCTION {name}()"))

        self.addCleanup(drop)
        before = self.snapshot(opportunity_id)
        client = TestClient(app, base_url="https://testserver", raise_server_exceptions=False)

        response = self.cancel(self.promoter, opportunity_id, client=client)

        self.assertEqual(response.status_code, 500)
        self.assertEqual(self.snapshot(opportunity_id), before)
        self.assertEqual(self.balances(self.promoter.id), (15_000, 15_000))


    def test_active_commitments_without_a_wallet_reject_the_cancellation(self):
        # Dades inconsistents: hi ha imports per retornar, però no hi ha on abonar-los.
        self.deposit(self.promoter.id, 30_000)
        opportunity_id = self.create_opportunity(
            self.promoter, publish=True, initial_contribution_cents=10_000
        )["id"]
        self.assertEqual(self.commit(self.promoter, opportunity_id, 5_000).status_code, 201)
        with self.isolated.begin() as connection:
            connection.execute(
                text("DELETE FROM wallets WHERE user_id = :id"), {"id": self.promoter.id}
            )
        before = self.snapshot(opportunity_id)
        client = TestClient(app, base_url="https://testserver", raise_server_exceptions=False)

        response = self.cancel(self.promoter, opportunity_id, client=client)

        self.assertEqual(response.status_code, 500)
        self.assertEqual(self.snapshot(opportunity_id), before)
        stored = self.stored(opportunity_id)
        self.assertEqual(
            (stored.status, stored.committed_cents), (OpportunityStatus.PUBLISHED, 15_000)
        )
        self.assertEqual(
            [(c.amount_cents, c.retired_at) for c in self.commitments(opportunity_id=opportunity_id)],
            [(10_000, None), (5_000, None)],
        )


class CancellationConcurrencyTest(CancellationTestCase):
    def test_a_contribution_that_arrives_first_blocks_the_cancellation(self):
        opportunity_id = self.create_opportunity(self.promoter, publish=True)["id"]
        investor = self.new_actor(available_cents=10_000)

        contribution, cancellation = self.race(
            opportunity_id,
            lambda client: self.commit(investor, opportunity_id, 5_000, client),
            lambda client: self.cancel(self.promoter, opportunity_id, client=client),
        )

        self.assertEqual(contribution.status_code, 201)
        self.assertEqual((cancellation.status_code, cancellation.json()), (409, NOT_MANAGEABLE))
        self.assertEqual(self.stored(opportunity_id).status, OpportunityStatus.PUBLISHED)
        self.assertEqual(self.balances(investor.id), (5_000, 5_000))

    def test_a_contribution_after_the_cancellation_is_rejected(self):
        opportunity_id = self.create_opportunity(self.promoter, publish=True)["id"]
        investor = self.new_actor(available_cents=10_000)

        cancellation, contribution = self.race(
            opportunity_id,
            lambda client: self.cancel(self.promoter, opportunity_id, client=client),
            lambda client: self.commit(investor, opportunity_id, 5_000, client),
        )

        self.assertEqual(cancellation.status_code, 200, cancellation.text)
        self.assertEqual(contribution.status_code, 404)
        self.assertEqual(self.balances(investor.id), (10_000, 0))
        self.assertEqual(self.commitments(opportunity_id=opportunity_id), [])

    def test_two_simultaneous_cancellations_return_the_amounts_once(self):
        self.deposit(self.promoter.id, 20_000)
        opportunity_id = self.create_opportunity(
            self.promoter, publish=True, initial_contribution_cents=10_000
        )["id"]

        first, second = self.race(
            opportunity_id,
            lambda client: self.cancel(self.promoter, opportunity_id, client=client),
            lambda client: self.cancel(self.promoter, opportunity_id, client=client),
        )

        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual((second.status_code, second.json()), (409, NOT_MANAGEABLE))
        self.assertEqual(self.balances(self.promoter.id), (20_000, 0))


if __name__ == "__main__":
    unittest.main()
