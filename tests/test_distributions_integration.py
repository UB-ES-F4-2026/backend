"""Repartiments reals: saldos, errors, idempotència i concurrència sobre PostgreSQL."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from uuid import uuid4

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import delete, event, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.acquisitions import complete_acquisition
from app.main import app
from app.models.distribution import Distribution, DistributionShare
from app.models.wallet import Wallet
from tests.integration_support import (
    THREAD_TIMEOUT,
    UNAUTHORIZED,
    Actor,
    IntegrationTestCase,
    payment_event,
)

NOT_FOUND = {"detail": "Opportunity not found"}
PROMOTER_REQUIRED = {"detail": "A promoting entity is required"}
NOT_COMPLETED = {"detail": "Acquisition not completed", "code": "acquisition_not_completed"}
INSUFFICIENT = {"detail": "Insufficient available balance", "code": "insufficient_balance"}
KEY_REUSED = {
    "detail": "Idempotency key already used with another amount",
    "code": "idempotency_key_reused",
}


class DistributionTestCase(IntegrationTestCase):
    database_prefix = "distributions_integration_test_"

    def setUp(self):
        super().setUp()
        self.owner = self.new_actor(promoter=True, available_cents=120_000)
        self.first = self.new_actor(available_cents=50_000)
        self.second = self.new_actor(available_cents=30_000)
        self.actors = (self.owner, self.first, self.second)

    def complete(self, opportunity_id: int) -> datetime:
        with self.Session() as db:
            opportunity, _ = complete_acquisition(db, opportunity_id)
            db.commit()
            return opportunity.acquisition_completed_at

    def funded(self, *, complete: bool = True) -> int:
        """Oportunitat de 1.000 €: entitat 200 €, primer 500 € (en dues parts), segon 300 €.

        Saldos disponibles després: entitat 100.000, primer 0 i segon 0.
        """
        opportunity_id = self.create_opportunity(
            self.owner, publish=True, initial_contribution_cents=20_000
        )["id"]
        # Una aportació retirada no participa en el repartiment.
        retired = self.commit(self.second, opportunity_id, 10_000).json()["commitment"]["id"]
        response = self.second.client.post(
            f"/api/opportunities/{opportunity_id}/commitments/{retired}/retire"
        )
        self.assertEqual(response.status_code, 200, response.text)
        for actor, amount in (
            (self.first, 30_000), (self.second, 30_000), (self.first, 20_000),
        ):
            response = self.commit(actor, opportunity_id, amount)
            self.assertEqual(response.status_code, 201, response.text)
        if complete:
            self.complete(opportunity_id)
        return opportunity_id

    @staticmethod
    def distribute(
        actor: Actor,
        opportunity_id: int,
        amount_cents: int,
        *,
        key: str | None = None,
        client: TestClient | None = None,
    ):
        return (client or actor.client).post(
            f"/api/opportunities/{opportunity_id}/distributions",
            json={"amount_cents": amount_cents, "idempotency_key": key or str(uuid4())},
            headers=actor.headers,
        )

    def available(self) -> list[int]:
        return [self.balances(actor.id)[0] for actor in self.actors]

    def distributions(self, opportunity_id: int) -> list[Distribution]:
        with self.Session() as db:
            return list(
                db.scalars(
                    select(Distribution)
                    .where(Distribution.opportunity_id == opportunity_id)
                    .order_by(Distribution.id)
                )
            )

    def shares(self, distribution_id: int) -> dict[int, int]:
        with self.Session() as db:
            return {
                share.user_id: share.amount_cents
                for share in db.scalars(
                    select(DistributionShare).where(
                        DistributionShare.distribution_id == distribution_id
                    )
                )
            }

    def assert_conflict(self, response, expected: dict) -> None:
        self.assertEqual((response.status_code, response.json()), (409, expected))
        self.assertEqual(response.headers["cache-control"], "no-store")


class DistributeFundsTest(DistributionTestCase):
    def test_amount_leaves_the_promoter_and_reaches_every_investor(self):
        opportunity_id = self.funded()
        committed = self.opportunity_committed(opportunity_id)
        self.assertEqual(self.available(), [100_000, 0, 0])

        response = self.distribute(self.owner, opportunity_id, 10_000)

        self.assertEqual(response.status_code, 201, response.text)
        self.assertEqual(response.headers["cache-control"], "no-store")
        stored = self.distributions(opportunity_id)
        self.assertEqual(len(stored), 1)
        body = response.json()
        created_at = datetime.fromisoformat(body["distribution"].pop("created_at"))
        self.assertEqual(created_at, stored[0].created_at)
        self.assertEqual(
            body,
            {
                "distribution": {
                    "id": stored[0].id,
                    "opportunity_id": opportunity_id,
                    "amount_cents": 10_000,
                },
                "investors_count": 3,
                "promoter_share_cents": 2_000,
                "wallet": {"available_cents": 92_000, "committed_cents": 0, "currency": "eur"},
            },
        )
        self.assertEqual((stored[0].user_id, stored[0].amount_cents), (self.owner.id, 10_000))
        self.assertEqual(
            self.shares(stored[0].id),
            {self.owner.id: 2_000, self.first.id: 5_000, self.second.id: 3_000},
        )
        self.assertEqual(self.available(), [92_000, 5_000, 3_000])
        self.assertEqual(self.opportunity_committed(opportunity_id), committed)
        # L'import rebut és saldo disponible: es pot retirar.
        self.assertEqual(self.withdraw(self.first, 5_000).status_code, 200)

    def test_leftover_cents_and_zero_shares(self):
        opportunity_id = self.funded()
        # 0,2 / 0,5 / 0,3 cèntims: tot per al residu més gran.
        response = self.distribute(self.owner, opportunity_id, 1)
        self.assertEqual(response.json()["promoter_share_cents"], 0)
        self.assertEqual(response.json()["investors_count"], 3)
        self.assertEqual(
            self.shares(response.json()["distribution"]["id"]), {self.first.id: 1}
        )
        # 666,6 / 1.666,5 / 999,9: els dos sobrants són per al segon i l'entitat.
        response = self.distribute(self.owner, opportunity_id, 3_333)
        self.assertEqual(
            self.shares(response.json()["distribution"]["id"]),
            {self.owner.id: 667, self.first.id: 1_666, self.second.id: 1_000},
        )
        self.assertEqual(sum(self.available()), 100_000)

    def test_tie_favours_the_oldest_investment_not_the_lowest_user_id(self):
        opportunity_id = self.create_opportunity(
            self.owner, publish=True, target_amount_cents=60_000
        )["id"]
        for actor in (self.second, self.first):
            self.assertEqual(self.commit(actor, opportunity_id, 30_000).status_code, 201)
        self.complete(opportunity_id)
        response = self.distribute(self.owner, opportunity_id, 101)
        self.assertEqual(response.json()["promoter_share_cents"], 0)
        self.assertEqual(
            self.shares(response.json()["distribution"]["id"]),
            {self.second.id: 51, self.first.id: 50},
        )

    def test_whole_balance_can_be_distributed_and_repeated_distributions_add_up(self):
        opportunity_id = self.funded()
        response = self.distribute(self.owner, opportunity_id, 100_000)
        self.assertEqual(response.json()["wallet"]["available_cents"], 20_000)
        self.assertEqual(self.distribute(self.owner, opportunity_id, 1_000).status_code, 201)
        self.assertEqual(self.available(), [19_200, 50_500, 30_300])
        self.assertEqual(len(self.distributions(opportunity_id)), 2)

    def test_business_opportunity_can_be_distributed(self):
        opportunity_id = self.create_opportunity(
            self.owner,
            publish=True,
            type="equity",
            real_estate=None,
            business={
                "sector": "health",
                "phase": "growth",
                "pre_investment_valuation_cents": 900_000,
            },
            target_amount_cents=40_000,
        )["id"]
        self.assertEqual(self.commit(self.first, opportunity_id, 40_000).status_code, 201)
        self.complete(opportunity_id)
        self.assertEqual(self.distribute(self.owner, opportunity_id, 700).status_code, 201)
        self.assertEqual(self.balances(self.first.id)[0], 10_700)

    def test_promoter_views_say_when_funds_can_be_distributed(self):
        opportunity_id = self.funded(complete=False)
        expected = (3, None, False)
        for completed_at in (None, self.complete):
            if completed_at is not None:
                expected = (3, completed_at(opportunity_id), True)
            listed = self.owner.client.get("/api/me/opportunities").json()["opportunities"]
            item = next(item for item in listed if item["id"] == opportunity_id)
            detail = self.owner.client.get(f"/api/me/opportunities/{opportunity_id}").json()
            for view in (item, detail):
                date = view["acquisition_completed_at"]
                self.assertEqual(
                    (
                        view["investors_count"],
                        datetime.fromisoformat(date) if date else None,
                        view["can_distribute"],
                    ),
                    expected,
                )


class DistributionErrorsTest(DistributionTestCase):
    def assert_untouched(self, opportunity_id: int, available: list[int]) -> None:
        self.assertEqual(self.distributions(opportunity_id), [])
        self.assertEqual(self.available(), available)

    def test_session_promoter_and_ownership(self):
        opportunity_id = self.funded()
        available = self.available()
        path = f"/api/opportunities/{opportunity_id}/distributions"
        body = {"amount_cents": 100, "idempotency_key": str(uuid4())}
        response = self.anonymous.post(path, json=body)
        self.assertEqual((response.status_code, response.json()), (401, UNAUTHORIZED))
        response = self.distribute(self.first, opportunity_id, 100)
        self.assertEqual((response.status_code, response.json()), (403, PROMOTER_REQUIRED))
        other = self.new_actor(promoter=True, available_cents=10_000)
        for actor, target in ((other, opportunity_id), (self.owner, 2_000_000_000)):
            response = self.distribute(actor, target, 100)
            self.assertEqual((response.status_code, response.json()), (404, NOT_FOUND))
        self.assertEqual(self.balances(other.id), (10_000, 0))
        self.assert_untouched(opportunity_id, available)

    def test_invalid_bodies(self):
        opportunity_id = self.funded()
        available = self.available()
        key = str(uuid4())
        for body in (
            {},
            {"amount_cents": 100},
            {"amount_cents": 100, "idempotency_key": "x"},
            {"amount_cents": 0, "idempotency_key": key},
            {"amount_cents": -5, "idempotency_key": key},
            {"amount_cents": 10.5, "idempotency_key": key},
            {"amount_cents": "100", "idempotency_key": key},
        ):
            with self.subTest(body=body):
                response = self.owner.client.post(
                    f"/api/opportunities/{opportunity_id}/distributions", json=body
                )
                self.assertEqual(response.status_code, 422)
        self.assert_untouched(opportunity_id, available)

    def test_funded_but_not_completed_is_a_conflict(self):
        opportunity_id = self.funded(complete=False)
        available = self.available()
        # També si el saldo no és suficient: el motiu és l'estat de l'oportunitat.
        for amount in (100, 10_000_000):
            self.assert_conflict(
                self.distribute(self.owner, opportunity_id, amount), NOT_COMPLETED
            )
        self.assert_untouched(opportunity_id, available)

    def test_balance_must_cover_the_whole_amount_even_if_part_comes_back(self):
        opportunity_id = self.funded()
        self.assert_conflict(
            self.distribute(self.owner, opportunity_id, 100_001), INSUFFICIENT
        )
        self.assert_untouched(opportunity_id, [100_000, 0, 0])

    def test_promoter_without_wallet_has_no_balance(self):
        opportunity_id = self.create_opportunity(
            self.owner, publish=True, target_amount_cents=30_000
        )["id"]
        self.assertEqual(self.commit(self.first, opportunity_id, 30_000).status_code, 201)
        self.complete(opportunity_id)
        with self.Session() as db:
            db.execute(delete(Wallet).where(Wallet.user_id == self.owner.id))
            db.commit()
        self.assert_conflict(self.distribute(self.owner, opportunity_id, 100), INSUFFICIENT)
        self.assertEqual(self.distributions(opportunity_id), [])

    def unexpected(self, opportunity_id: int, key: str):
        with TestClient(
            app, base_url="https://testserver", raise_server_exceptions=False
        ) as client:
            return self.distribute(self.owner, opportunity_id, 1_000, key=key, client=client)

    def test_investor_without_wallet_rolls_everything_back(self):
        opportunity_id = self.funded()
        with self.Session() as db:
            db.execute(delete(Wallet).where(Wallet.user_id == self.second.id))
            db.commit()
        self.assertEqual(self.unexpected(opportunity_id, str(uuid4())).status_code, 500)
        self.assertEqual(self.distributions(opportunity_id), [])
        self.assertEqual(self.balances(self.owner.id), (100_000, 0))
        self.assertEqual(self.balances(self.first.id), (0, 0))

    def test_failed_commit_leaves_no_trace_and_the_same_key_can_be_retried(self):
        opportunity_id = self.funded()
        key = str(uuid4())

        def fail(session):
            if any(isinstance(item, Distribution) for item in session.identity_map.values()):
                raise RuntimeError("injected commit failure")

        event.listen(Session, "before_commit", fail)
        try:
            self.assertEqual(self.unexpected(opportunity_id, key).status_code, 500)
        finally:
            event.remove(Session, "before_commit", fail)
        self.assert_untouched(opportunity_id, [100_000, 0, 0])
        response = self.distribute(self.owner, opportunity_id, 1_000, key=key)
        self.assertEqual(response.status_code, 201)
        self.assertEqual(self.available(), [99_200, 500, 300])


class DistributionIdempotencyTest(DistributionTestCase):
    def test_retry_returns_the_same_distribution_without_moving_funds(self):
        opportunity_id = self.funded()
        key = str(uuid4())
        first = self.distribute(self.owner, opportunity_id, 10_000, key=key)
        retry = self.distribute(self.owner, opportunity_id, 10_000, key=key)
        self.assertEqual((retry.status_code, retry.json()), (201, first.json()))
        self.assertEqual(self.available(), [92_000, 5_000, 3_000])
        self.assertEqual(len(self.distributions(opportunity_id)), 1)

    def test_retry_works_without_enough_balance_and_returns_the_current_one(self):
        opportunity_id = self.funded()
        key = str(uuid4())
        self.assertEqual(
            self.distribute(self.owner, opportunity_id, 100_000, key=key).status_code, 201
        )
        self.assertEqual(self.withdraw(self.owner, 15_000).status_code, 200)
        retry = self.distribute(self.owner, opportunity_id, 100_000, key=key)
        self.assertEqual(retry.status_code, 201)
        self.assertEqual(
            (retry.json()["wallet"]["available_cents"], retry.json()["promoter_share_cents"]),
            (5_000, 20_000),
        )

    def test_retry_when_the_promoter_has_no_share(self):
        opportunity_id = self.funded()
        key = str(uuid4())
        for _ in range(2):
            response = self.distribute(self.owner, opportunity_id, 1, key=key)
            self.assertEqual(response.json()["promoter_share_cents"], 0)
        self.assertEqual(self.available(), [99_999, 1, 0])

    def test_same_key_with_another_amount_is_a_conflict(self):
        opportunity_id = self.funded()
        key = str(uuid4())
        self.assertEqual(
            self.distribute(self.owner, opportunity_id, 10_000, key=key).status_code, 201
        )
        self.assert_conflict(
            self.distribute(self.owner, opportunity_id, 10_001, key=key), KEY_REUSED
        )
        self.assertEqual(self.available(), [92_000, 5_000, 3_000])

    def test_the_key_only_identifies_a_distribution_of_its_opportunity(self):
        key = str(uuid4())
        ids = []
        for actor in (self.first, self.second):
            opportunity_id = self.create_opportunity(
                self.owner, publish=True, target_amount_cents=30_000
            )["id"]
            self.assertEqual(self.commit(actor, opportunity_id, 30_000).status_code, 201)
            self.complete(opportunity_id)
            response = self.distribute(self.owner, opportunity_id, 1_000, key=key)
            self.assertEqual(response.status_code, 201)
            ids.append(response.json()["distribution"]["id"])
        self.assertEqual(len(set(ids)), 2)
        self.assertEqual(self.available(), [118_000, 21_000, 1_000])


class DistributionConcurrencyTest(DistributionTestCase):
    def test_two_distributions_never_overdraw_the_promoter(self):
        opportunity_id = self.funded()

        def call(client):
            return self.distribute(self.owner, opportunity_id, 70_000, client=client)

        responses = self.simultaneous([call, call], queued_behind_wallet_of=self.owner.id)
        self.assertEqual(sorted(r.status_code for r in responses), [201, 409])
        self.assertIn(INSUFFICIENT, [r.json() for r in responses])
        self.assertEqual(self.available(), [44_000, 35_000, 21_000])

    def test_simultaneous_requests_with_the_same_key_distribute_once(self):
        opportunity_id = self.funded()
        key = str(uuid4())

        def call(client):
            return self.distribute(self.owner, opportunity_id, 10_000, key=key, client=client)

        responses = self.simultaneous([call] * 3, queued_behind_wallet_of=self.owner.id)
        self.assertEqual([r.status_code for r in responses], [201] * 3)
        self.assertEqual(len({r.json()["distribution"]["id"] for r in responses}), 1)
        self.assertEqual(self.available(), [92_000, 5_000, 3_000])

    def test_distribution_racing_a_withdrawal_of_the_promoter(self):
        opportunity_id = self.funded()
        distributed, withdrawn = self.simultaneous(
            [
                lambda client: self.distribute(
                    self.owner, opportunity_id, 70_000, client=client
                ),
                lambda client: self.withdraw(self.owner, 90_000, client=client),
            ],
            queued_behind_wallet_of=self.owner.id,
        )
        # Qui arriba primer al wallet guanya; l'altre ja no té prou saldo.
        self.assertIn(
            ((distributed.status_code, withdrawn.status_code), self.available()),
            (
                ((201, 409), [44_000, 35_000, 21_000]),
                ((409, 200), [10_000, 0, 0]),
            ),
        )

    def test_deposit_of_an_investor_racing_a_distribution_is_preserved(self):
        opportunity_id = self.funded()
        responses = self.simultaneous(
            [
                lambda client: self.distribute(
                    self.owner, opportunity_id, 10_000, client=client
                ),
                lambda client: self.post_event(
                    payment_event(self.first.id, 1_000), client=client
                ),
            ],
            queued_behind_wallet_of=self.first.id,
        )
        self.assertEqual([r.status_code for r in responses], [201, 200])
        self.assertEqual(self.available(), [92_000, 6_000, 3_000])

    def test_promoters_invested_in_each_other_do_not_deadlock(self):
        # Ids ascendents: entitat, tercer i altra entitat. Si cada repartiment bloquegés
        # primer el wallet del seu promotor, amb el tercer retingut s'esperarien entre si.
        third = self.first
        other = self.new_actor(promoter=True, available_cents=100_000)
        self.assertLess(self.owner.id, third.id)
        self.assertLess(third.id, other.id)
        ids = []
        for promoter, investor in ((self.owner, other), (other, self.owner)):
            opportunity_id = self.create_opportunity(
                promoter, publish=True, target_amount_cents=20_000
            )["id"]
            for actor in (investor, third):
                self.assertEqual(self.commit(actor, opportunity_id, 10_000).status_code, 201)
            self.complete(opportunity_id)
            ids.append(opportunity_id)
        # L'ordre d'arribada és fix: la primera petició ja espera quan surt la segona.
        with ThreadPoolExecutor(max_workers=2) as pool:
            with self.wallet_locked(third.id):
                futures = []
                for promoter, opportunity_id, amount in (
                    (self.owner, ids[0], 4_000), (other, ids[1], 6_000),
                ):
                    futures.append(
                        pool.submit(
                            self.distribute, promoter, opportunity_id, amount,
                            client=self.new_client(),
                        )
                    )
                    self.wait_until_blocked(len(futures))
            responses = [future.result(timeout=THREAD_TIMEOUT) for future in futures]
        self.assertEqual([r.status_code for r in responses], [201, 201])
        self.assertEqual(
            [self.balances(actor.id)[0] for actor in (self.owner, third, other)],
            [109_000, 35_000, 86_000],
        )


class DistributionMigrationTest(DistributionTestCase):
    def migrate(self, direction: str, revision: str) -> None:
        config = Config("/app/alembic.ini")
        with self.isolated.begin() as connection:
            config.attributes["connection"] = connection
            getattr(command, direction)(config, revision)

    def table_names(self) -> set[str]:
        with self.isolated.connect() as connection:
            return set(
                connection.scalars(
                    text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
                )
            )

    def test_round_trip_constraints_and_protected_downgrade(self):
        tables = {"distributions", "distribution_shares"}
        opportunity_id = self.funded()
        self.migrate("downgrade", "9161fe712f8a")
        self.assertFalse(tables & self.table_names())
        self.migrate("upgrade", "head")
        self.assertLessEqual(tables, self.table_names())
        self.assertEqual(self.available(), [100_000, 0, 0])

        response = self.distribute(self.owner, opportunity_id, 1_000)
        distribution_id = response.json()["distribution"]["id"]
        key = self.distributions(opportunity_id)[0].idempotency_key
        for row in (
            # Una part de 0 cèntims, una segona part del mateix compte i una clau repetida.
            DistributionShare(
                distribution_id=distribution_id, user_id=self.new_actor().id, amount_cents=0
            ),
            DistributionShare(
                distribution_id=distribution_id, user_id=self.first.id, amount_cents=1
            ),
            Distribution(
                opportunity_id=opportunity_id,
                user_id=self.owner.id,
                amount_cents=1_000,
                idempotency_key=key,
            ),
        ):
            with self.subTest(row=row), self.Session() as db:
                db.add(row)
                with self.assertRaises(IntegrityError):
                    db.commit()

        with self.assertRaisesRegex(RuntimeError, "distributions exist"):
            self.migrate("downgrade", "9161fe712f8a")
        self.assertEqual(len(self.distributions(opportunity_id)), 1)
