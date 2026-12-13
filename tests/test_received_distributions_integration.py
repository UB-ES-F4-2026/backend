"""Imports rebuts a «Mis inversiones»: agrupació, totals, ordre i privadesa (US08.3)."""
from datetime import datetime
from decimal import Decimal
from uuid import uuid4

from tests.integration_support import NO_INVESTMENTS, UNAUTHORIZED, Actor
from tests.test_distributions_integration import DistributionTestCase

URL = "/api/me/commitments"
INVESTMENT_FIELDS = {
    "opportunity", "completed_at", "estimated_equity", "invested_cents",
    "received_cents", "contributions", "distributions",
}


class ReceivedDistributionsTestCase(DistributionTestCase):
    database_prefix = "received_distributions_test_"

    def mine(self, actor: Actor) -> dict:
        response = actor.client.get(URL)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers["cache-control"], "no-store")
        return response.json()

    def investment(self, actor: Actor) -> dict:
        (investment,) = self.mine(actor)["investments"]
        return investment

    def distribute_ok(self, opportunity_id: int, amount_cents: int, **changes) -> dict:
        response = self.distribute(self.owner, opportunity_id, amount_cents, **changes)
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()["distribution"]


class ReceivedDistributionsTest(ReceivedDistributionsTestCase):
    def test_contributions_to_one_opportunity_are_a_single_investment(self):
        opportunity_id = self.funded()
        made = [self.distribute_ok(opportunity_id, amount) for amount in (10_000, 2_000)]

        body = self.mine(self.first)

        self.assertEqual(body["commitments"], [])
        (investment,) = body["investments"]
        self.assertEqual(set(investment), INVESTMENT_FIELDS)
        self.assertEqual(investment["opportunity"]["id"], opportunity_id)
        self.assertEqual(investment["opportunity"]["funding_status"], "funded")
        self.assertIsNotNone(investment["completed_at"])
        self.assertIsNone(investment["estimated_equity"])
        # Dues aportacions (300 € i 200 €); els repartiments hi surten una sola vegada.
        self.assertEqual(investment["invested_cents"], 50_000)
        self.assertEqual(
            [item["amount_cents"] for item in investment["contributions"]], [20_000, 30_000]
        )
        for item in investment["contributions"]:
            self.assertEqual(set(item), {"id", "amount_cents", "created_at"})
        # La meitat de cada repartiment, amb la data i l'hora en què es va fer.
        self.assertEqual(
            investment["distributions"],
            [
                {"id": made[1]["id"], "amount_cents": 1_000, "created_at": made[1]["created_at"]},
                {"id": made[0]["id"], "amount_cents": 5_000, "created_at": made[0]["created_at"]},
            ],
        )
        dates = [datetime.fromisoformat(item["created_at"]) for item in investment["distributions"]]
        self.assertEqual(dates, sorted(dates, reverse=True))
        self.assertTrue(all(date.tzinfo is not None for date in dates))
        self.assertEqual(investment["received_cents"], 6_000)
        # El rebut és exactament el que ha entrat al saldo disponible.
        self.assertEqual(self.balances(self.first.id), (6_000, 0))
        self.assertEqual(
            body["summary"],
            {
                "total_committed_cents": 0,
                "commitments_count": 0,
                "in_funding_count": 0,
                "total_invested_cents": 50_000,
                "total_received_cents": 6_000,
            },
        )

    def test_totals_add_up_every_investment_and_reserved_ones_stay_apart(self):
        older = self.funded()
        newer = self.create_opportunity(self.owner, publish=True, target_amount_cents=60_000)["id"]
        reserved = self.create_opportunity(self.owner, publish=True)["id"]
        self.deposit(self.first.id, 75_000)
        self.assertEqual(self.commit(self.first, newer, 60_000).status_code, 201)
        self.complete(newer)
        commitments = []
        # En finançament, cada aportació continua per separat.
        for amount in (10_000, 5_000):
            response = self.commit(self.first, reserved, amount)
            self.assertEqual(response.status_code, 201, response.text)
            commitments.append(response.json()["commitment"]["id"])
        self.distribute_ok(older, 10_000)
        self.distribute_ok(newer, 500)

        body = self.mine(self.first)

        self.assertEqual(
            [
                (item["opportunity"]["id"], item["invested_cents"], item["received_cents"])
                for item in body["investments"]
            ],
            [(newer, 60_000, 500), (older, 50_000, 5_000)],
        )
        self.assertEqual([item["id"] for item in body["commitments"]], commitments[::-1])
        for item in body["commitments"]:
            self.assertEqual(
                set(item),
                {"id", "amount_cents", "created_at", "estimated_equity", "can_retire", "opportunity"},
            )
        self.assertEqual(
            body["summary"],
            {
                "total_committed_cents": 15_000,
                "commitments_count": 2,
                "in_funding_count": 2,
                "total_invested_cents": 110_000,
                "total_received_cents": 5_500,
            },
        )

    def test_completed_investment_without_distributions(self):
        self.funded()
        investment = self.investment(self.first)
        self.assertEqual((investment["received_cents"], investment["distributions"]), (0, []))

    def test_funded_but_not_completed_is_still_reserved(self):
        self.funded(complete=False)
        body = self.mine(self.first)
        self.assertEqual(body["investments"], [])
        self.assertEqual([item["amount_cents"] for item in body["commitments"]], [20_000, 30_000])
        self.assertEqual(
            {key: body["summary"][key] for key in NO_INVESTMENTS}, NO_INVESTMENTS
        )

    def test_a_retired_contribution_is_not_part_of_the_investment(self):
        # `funded` retira una aportació de 100 € del segon inversor.
        self.funded()
        investment = self.investment(self.second)
        self.assertEqual(investment["invested_cents"], 30_000)
        self.assertEqual([item["amount_cents"] for item in investment["contributions"]], [30_000])

    def test_retries_and_shares_of_zero_cents_are_not_listed(self):
        opportunity_id = self.funded()
        key = str(uuid4())
        for _ in range(2):
            self.distribute_ok(opportunity_id, 10_000, key=key)
        # Un cèntim: només correspon al primer inversor, que té el residu més gran.
        self.distribute_ok(opportunity_id, 1)
        for actor, expected in ((self.first, [1, 5_000]), (self.second, [3_000])):
            investment = self.investment(actor)
            self.assertEqual(
                [item["amount_cents"] for item in investment["distributions"]], expected
            )
            self.assertEqual(investment["received_cents"], sum(expected))

    def test_equity_is_estimated_over_the_whole_investment(self):
        opportunity_id = self.create_opportunity(
            self.owner,
            publish=True,
            type="equity",
            real_estate=None,
            business={
                "sector": "health", "phase": "growth", "pre_investment_valuation_cents": 900_000,
            },
        )["id"]
        self.deposit(self.first.id, 50_000)
        for amount in (40_000, 60_000):
            self.assertEqual(self.commit(self.first, opportunity_id, amount).status_code, 201)
        self.complete(opportunity_id)
        # 1.000 € sobre 9.000 € de valoració prèvia més 1.000 € d'objectiu.
        self.assertEqual(Decimal(self.investment(self.first)["estimated_equity"]), Decimal(10))


class ReceivedDistributionsPrivacyTest(ReceivedDistributionsTestCase):
    def test_each_account_only_sees_its_own_share_including_the_promoter(self):
        opportunity_id = self.funded()
        self.distribute_ok(opportunity_id, 10_000)
        for actor, invested, received in (
            # L'entitat veu el que li correspon com a inversora, no els 100 € repartits.
            (self.owner, 20_000, 2_000),
            (self.first, 50_000, 5_000),
            (self.second, 30_000, 3_000),
        ):
            body = self.mine(actor)
            (investment,) = body["investments"]
            self.assertEqual(investment["invested_cents"], invested)
            (item,) = investment["distributions"]
            self.assertEqual(set(item), {"id", "amount_cents", "created_at"})
            self.assertEqual(item["amount_cents"], received)
            self.assertEqual(body["summary"]["total_received_cents"], received)

    def test_promoter_without_investment_and_outsiders_see_nothing(self):
        opportunity_id = self.create_opportunity(
            self.owner, publish=True, target_amount_cents=50_000
        )["id"]
        self.assertEqual(self.commit(self.first, opportunity_id, 50_000).status_code, 201)
        self.complete(opportunity_id)
        self.distribute_ok(opportunity_id, 10_000)
        for actor in (self.owner, self.second):
            body = self.mine(actor)
            self.assertEqual(body["investments"], [])
            self.assertEqual(body["summary"]["total_received_cents"], 0)

    def test_requires_a_session(self):
        response = self.anonymous.get(URL)
        self.assertEqual((response.status_code, response.json()), (401, UNAUTHORIZED))
