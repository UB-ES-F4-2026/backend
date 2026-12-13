"""Consulta dels repartiments d'una oportunitat pròpia: total, ordre, privadesa i errors (US08.2)."""
from datetime import datetime
from uuid import uuid4

from tests.integration_support import UNAUTHORIZED
from tests.test_distributions_integration import (
    NOT_FOUND,
    PROMOTER_REQUIRED,
    DistributionTestCase,
)

# Només l'import total i la data de cada repartiment: cap part ni identitat d'inversors.
FIELDS = {"id", "opportunity_id", "amount_cents", "created_at"}


def history_path(opportunity_id: int) -> str:
    return f"/api/me/opportunities/{opportunity_id}/distributions"


class DistributionHistoryTestCase(DistributionTestCase):
    database_prefix = "distribution_history_test_"

    def history(self, opportunity_id: int) -> list[dict]:
        response = self.owner.client.get(history_path(opportunity_id))
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers["cache-control"], "no-store")
        return response.json()

    def totals(self, opportunity_id: int) -> tuple[int, int]:
        """Total repartit a la llista de «Mis oportunidades» i al detall."""
        listed = self.owner.client.get("/api/me/opportunities").json()["opportunities"]
        item = next(item for item in listed if item["id"] == opportunity_id)
        detail = self.owner.client.get(f"/api/me/opportunities/{opportunity_id}").json()
        return item["distributed_cents"], detail["distributed_cents"]


class DistributionHistoryTest(DistributionHistoryTestCase):
    def test_every_distribution_with_its_date_and_amount_from_newest_to_oldest(self):
        opportunity_id = self.funded()
        made = []
        for amount in (10_000, 3_333, 1):
            response = self.distribute(self.owner, opportunity_id, amount)
            self.assertEqual(response.status_code, 201, response.text)
            made.append(response.json()["distribution"])

        history = self.history(opportunity_id)

        self.assertEqual(history, made[::-1])
        self.assertEqual([item["amount_cents"] for item in history], [1, 3_333, 10_000])
        dates = [datetime.fromisoformat(item["created_at"]) for item in history]
        self.assertEqual(dates, sorted(dates, reverse=True))
        self.assertEqual(self.totals(opportunity_id), (13_334, 13_334))

    def test_no_distributions_is_an_empty_list_and_a_zero_total(self):
        completed = self.funded()
        # Els inversors ja ho han invertit tot: tornen a tenir saldo per a la segona.
        self.deposit(self.first.id, 50_000)
        self.deposit(self.second.id, 30_000)
        not_completed = self.funded(complete=False)
        for opportunity_id in (completed, not_completed):
            self.assertEqual(self.history(opportunity_id), [])
            self.assertEqual(self.totals(opportunity_id), (0, 0))

    def test_a_new_distribution_is_listed_first_and_added_to_the_total(self):
        opportunity_id = self.funded()
        for amount, total in ((10_000, 10_000), (2_500, 12_500)):
            response = self.distribute(self.owner, opportunity_id, amount)
            self.assertEqual(response.status_code, 201, response.text)
            self.assertEqual(self.history(opportunity_id)[0], response.json()["distribution"])
            self.assertEqual(self.totals(opportunity_id), (total, total))

    def test_retries_and_rejected_distributions_are_not_listed(self):
        opportunity_id = self.funded()
        key = str(uuid4())
        for _ in range(2):
            self.assertEqual(
                self.distribute(self.owner, opportunity_id, 10_000, key=key).status_code, 201
            )
        # Supera el saldo disponible de l'entitat: no es reparteix.
        self.assertEqual(self.distribute(self.owner, opportunity_id, 200_000).status_code, 409)
        self.assertEqual([item["amount_cents"] for item in self.history(opportunity_id)], [10_000])
        self.assertEqual(self.totals(opportunity_id), (10_000, 10_000))

    def test_each_opportunity_only_lists_its_own_distributions(self):
        opportunity_id = self.funded()
        other_id = self.create_opportunity(self.owner, publish=True, target_amount_cents=60_000)["id"]
        self.deposit(self.first.id, 60_000)
        self.assertEqual(self.commit(self.first, other_id, 60_000).status_code, 201)
        self.complete(other_id)
        for target, amount in ((opportunity_id, 10_000), (other_id, 500)):
            self.assertEqual(self.distribute(self.owner, target, amount).status_code, 201)

        for target, amount in ((opportunity_id, 10_000), (other_id, 500)):
            (item,) = self.history(target)
            self.assertEqual((item["opportunity_id"], item["amount_cents"]), (target, amount))
            self.assertEqual(self.totals(target), (amount, amount))

    def test_no_investor_identity_or_share_is_exposed(self):
        opportunity_id = self.funded()
        self.assertEqual(self.distribute(self.owner, opportunity_id, 10_000).status_code, 201)
        (item,) = self.history(opportunity_id)
        # L'import és el total repartit, no la part de cap inversor (2.000, 5.000 i 3.000).
        self.assertEqual(set(item), FIELDS)
        self.assertEqual(item["amount_cents"], 10_000)


class DistributionHistoryErrorsTest(DistributionHistoryTestCase):
    def test_session_promoter_and_ownership(self):
        opportunity_id = self.funded()
        self.assertEqual(self.distribute(self.owner, opportunity_id, 10_000).status_code, 201)
        path = history_path(opportunity_id)

        response = self.anonymous.get(path)
        self.assertEqual((response.status_code, response.json()), (401, UNAUTHORIZED))
        # Un inversor que hi ha rebut una part no és l'entitat promotora.
        response = self.first.client.get(path)
        self.assertEqual((response.status_code, response.json()), (403, PROMOTER_REQUIRED))
        other = self.new_actor(promoter=True)
        for actor, target in ((other, opportunity_id), (self.owner, 2_000_000_000)):
            response = actor.client.get(history_path(target))
            self.assertEqual((response.status_code, response.json()), (404, NOT_FOUND))
        # L'altra entitat tampoc no en veu el total a les seves oportunitats.
        listed = other.client.get("/api/me/opportunities").json()["opportunities"]
        self.assertNotIn(opportunity_id, [item["id"] for item in listed])
