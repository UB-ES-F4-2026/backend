"""Revisar les oportunitats pendents: llista, fitxa, aprovació i rebuig (US07.1).

Les oportunitats es creen per la ruta real, i per tant pendents de revisió; l'edició
i la cancel·lació també són les del promotor (US06.2). Només el termini vençut es
força per ORM, perquè la creació no l'admet.
"""
import unittest
from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient
from sqlalchemy import text, update

from integration_support import PNG_IMAGE, UNAUTHORIZED, Actor
from test_opportunity_editing_integration import NOT_MANAGEABLE, EditingTestCase

from app import moderators
from app.main import app
from app.models.opportunity import Opportunity, OpportunityStatus
from app.models.promoting_entity import PromotingEntity

PENDING_URL = "/api/moderation/opportunities/pending"
SUMMARY_URL = "/api/moderation/summary"
MODERATOR_REQUIRED = {"detail": "Moderator required"}
NOT_FOUND = {"detail": "Opportunity not found"}
NOT_PENDING = {"detail": "Opportunity is not pending review", "code": "not_pending"}
CHANGED = {"detail": "Opportunity has changed", "code": "opportunity_changed"}
DEADLINE_PASSED = {"detail": "Opportunity deadline has passed", "code": "deadline_passed"}
EQUITY = {
    "type": "equity",
    "real_estate": None,
    "business": {
        "sector": "health",
        "phase": "growth",
        "pre_investment_valuation_cents": 900_000,
    },
}


def detail_url(opportunity_id) -> str:
    return f"/api/moderation/opportunities/{opportunity_id}"


class ReviewTestCase(EditingTestCase):
    """Cada prova comença sense cap oportunitat pendent de revisió."""

    database_prefix = "opportunity_review_integration_test_"

    def setUp(self):
        super().setUp()
        # La base de dades és de la classe: les oportunitats de les proves anteriors
        # es rebutgen perquè no surtin a la llista ni comptin al panell d'aquesta.
        with self.Session() as db:
            db.execute(
                update(Opportunity).values(status=OpportunityStatus.REJECTED, date_closed=None)
            )
            db.commit()
        self.moderator = self.new_moderator()

    def new_moderator(self) -> Actor:
        actor = self.new_actor()
        with self.Session() as db:
            self.assertTrue(moderators.set_moderator(db, actor.email, True))
            db.commit()
        return actor

    def pending(self, **changes) -> int:
        """Una proposta pendent de revisió, creada per la ruta del promotor."""
        return self.create_opportunity(self.promoter, **changes)["id"]

    @staticmethod
    def decide(
        decision: str, opportunity_id, version=1, *, actor: Actor | None = None, client=None
    ):
        return (client or (actor.client if actor else None)).post(
            f"/api/moderation/opportunities/{opportunity_id}/{decision}",
            json={"version": version},
            headers=actor.headers if actor else {},
        )

    def decide_ok(self, decision: str, opportunity_id, version=1, actor=None) -> dict:
        response = self.decide(decision, opportunity_id, version, actor=actor or self.moderator)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers["cache-control"], "no-store")
        return response.json()

    def conflict(self, response, expected: dict) -> None:
        self.assertEqual((response.status_code, response.json()), (409, expected))
        self.assertEqual(response.headers["cache-control"], "no-store")

    def pending_list(self, actor: Actor | None = None) -> list[dict]:
        response = (actor or self.moderator).client.get(PENDING_URL)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers["cache-control"], "no-store")
        return response.json()

    def moderation_detail(self, opportunity_id) -> dict:
        response = self.moderator.client.get(detail_url(opportunity_id))
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def legal_name(self, user_id: int) -> str:
        with self.Session() as db:
            return db.get(PromotingEntity, user_id).legal_name

    def review_snapshot(self, opportunity_id: int) -> dict:
        """Tot el que una decisió rebutjada no pot haver tocat."""
        stored = self.stored(opportunity_id)
        return {
            **self.snapshot(opportunity_id),
            "review": (stored.version, stored.reviewed_by_id, stored.reviewed_at),
        }

    def expire(self, opportunity_id: int) -> None:
        self.update_opportunity(opportunity_id, deadline=datetime.now(UTC) - timedelta(minutes=1))


class PendingListTest(ReviewTestCase):
    def test_lists_only_pending_proposals_of_both_types_with_their_version(self):
        real_estate = self.pending()
        equity = self.pending(**EQUITY)
        self.pending(publish=True)
        cancelled = self.pending()
        self.assertEqual(self.cancel(cancelled).status_code, 200)
        approved, rejected = self.pending(), self.pending()
        self.decide_ok("approve", approved)
        self.decide_ok("reject", rejected)
        name = self.legal_name(self.promoter.id)

        listed = self.pending_list()

        # Primer les que fa més temps que esperen.
        self.assertEqual(
            listed,
            [
                {
                    "id": real_estate,
                    "title": self.stored(real_estate).title,
                    "type": "real_estate",
                    "promoter_legal_name": name,
                    "version": 1,
                },
                {
                    "id": equity,
                    "title": self.stored(equity).title,
                    "type": "equity",
                    "promoter_legal_name": name,
                    "version": 1,
                },
            ],
        )

    def cancel(self, opportunity_id):
        return self.promoter.client.post(
            f"/api/opportunities/{opportunity_id}/cancel", headers=self.promoter.headers
        )

    def test_each_row_names_its_own_promoter(self):
        other = self.new_actor(promoter=True)
        mine = self.pending()
        theirs = self.create_opportunity(other)["id"]

        names = {item["id"]: item["promoter_legal_name"] for item in self.pending_list()}

        self.assertEqual(
            names,
            {mine: self.legal_name(self.promoter.id), theirs: self.legal_name(other.id)},
        )

    def test_a_proposal_past_its_deadline_is_still_pending(self):
        opportunity_id = self.pending()
        self.expire(opportunity_id)

        self.assertEqual([item["id"] for item in self.pending_list()], [opportunity_id])

    def test_without_pending_proposals_the_list_is_empty(self):
        self.pending(publish=True)

        self.assertEqual(self.pending_list(), [])

    def test_the_list_requires_a_moderator(self):
        self.pending()

        response = self.anonymous.get(PENDING_URL)
        self.assertEqual((response.status_code, response.json()), (401, UNAUTHORIZED))
        response = self.promoter.client.get(PENDING_URL)
        self.assertEqual((response.status_code, response.json()), (403, MODERATOR_REQUIRED))


class ModerationDetailTest(ReviewTestCase):
    def test_the_detail_of_a_pending_proposal_carries_its_version(self):
        for changes in ({}, EQUITY):
            with self.subTest(type=changes.get("type", "real_estate")):
                opportunity_id = self.pending(**changes)

                detail = self.moderation_detail(opportunity_id)

                self.assertEqual(
                    (detail["id"], detail["status"], detail["version"]),
                    (opportunity_id, "draft", 1),
                )
                self.assertEqual(
                    detail["promoter"]["legal_name"], self.legal_name(self.promoter.id)
                )
                specific = "business" if changes else "real_estate"
                self.assertIsNotNone(detail[specific])
                self.assertEqual(len(detail["images"]), 1)

    def test_after_an_edit_the_detail_shows_the_new_data_and_version(self):
        opportunity_id = self.pending()
        self.edit_ok(opportunity_id, {"title": "Proposta revisada"})

        detail = self.moderation_detail(opportunity_id)

        self.assertEqual((detail["title"], detail["version"]), ("Proposta revisada", 2))

    def test_any_opportunity_is_still_available_for_the_acquisitions(self):
        """La US07.2 consulta per aquesta ruta les finançades, que ja no són pendents."""
        opportunity_id = self.pending(publish=True)

        detail = self.moderation_detail(opportunity_id)

        self.assertEqual((detail["status"], detail["version"]), ("published", 1))

    def test_the_public_detail_does_not_expose_the_version(self):
        opportunity_id = self.pending(publish=True)

        response = self.anonymous.get(f"/api/opportunities/{opportunity_id}")

        self.assertEqual(response.status_code, 200)
        self.assertNotIn("version", response.json())

    def test_the_detail_requires_a_moderator(self):
        opportunity_id = self.pending()

        response = self.anonymous.get(detail_url(opportunity_id))
        self.assertEqual((response.status_code, response.json()), (401, UNAUTHORIZED))
        response = self.promoter.client.get(detail_url(opportunity_id))
        self.assertEqual((response.status_code, response.json()), (403, MODERATOR_REQUIRED))


class ApproveTest(ReviewTestCase):
    def test_approving_publishes_it_and_records_who_decided(self):
        self.deposit(self.promoter.id, 30_000)
        opportunity_id = self.pending(initial_contribution_cents=10_000)
        self.assertEqual(self.balances(self.promoter.id), (20_000, 10_000))

        body = self.decide_ok("approve", opportunity_id)

        stored = self.stored(opportunity_id)
        self.assertEqual(
            body,
            {
                "id": opportunity_id,
                "title": stored.title,
                "type": "real_estate",
                "status": "published",
                "date_published": body["date_published"],
                "reviewed_at": body["reviewed_at"],
            },
        )
        self.assertEqual(
            (stored.status, stored.reviewed_by_id, stored.version),
            (OpportunityStatus.PUBLISHED, self.moderator.id, 1),
        )
        self.assertIsNotNone(stored.date_published)
        self.assertEqual(stored.reviewed_at, stored.date_published)
        self.assertIn(opportunity_id, self.catalog_ids())
        self.assertEqual(self.anonymous.get(f"/api/opportunities/{opportunity_id}").status_code, 200)

    def test_the_initial_contribution_keeps_its_amount_and_counts_once(self):
        self.deposit(self.promoter.id, 30_000)
        opportunity_id = self.pending(initial_contribution_cents=10_000)

        self.decide_ok("approve", opportunity_id)

        self.assertEqual(self.balances(self.promoter.id), (20_000, 10_000))
        self.assertEqual(self.opportunity_committed(opportunity_id), 10_000)
        self.assertEqual(
            [(c.amount_cents, c.is_initial, c.retired_at) for c in
             self.commitments(opportunity_id=opportunity_id)],
            [(10_000, True, None)],
        )
        item = self.my_item(opportunity_id)
        self.assertEqual(
            (item["funding_status"], item["committed_cents"]), ("in_funding", 10_000)
        )
        summary = self.promoter.client.get("/api/me/opportunities").json()["summary"]
        self.assertEqual(
            summary,
            {
                "committed_cents": 10_000,
                "published_count": 1,
                "in_funding_count": 1,
                "pending_review_count": 0,
            },
        )

    def test_a_proposal_past_its_deadline_cannot_be_approved_but_can_be_rejected(self):
        opportunity_id = self.pending()
        self.expire(opportunity_id)
        before = self.review_snapshot(opportunity_id)

        self.conflict(self.decide("approve", opportunity_id, actor=self.moderator), DEADLINE_PASSED)

        self.assertEqual(self.review_snapshot(opportunity_id), before)
        self.assertEqual([item["id"] for item in self.pending_list()], [opportunity_id])
        self.assertEqual(self.decide_ok("reject", opportunity_id)["status"], "rejected")


class RejectTest(ReviewTestCase):
    def test_rejecting_returns_the_initial_contribution_to_the_promoter_once(self):
        self.deposit(self.promoter.id, 30_000)
        opportunity_id = self.pending(initial_contribution_cents=10_000)

        body = self.decide_ok("reject", opportunity_id)

        self.assertEqual((body["status"], body["date_published"]), ("rejected", None))
        self.assertEqual(self.balances(self.promoter.id), (30_000, 0))
        stored = self.stored(opportunity_id)
        self.assertEqual(
            (stored.status, stored.committed_cents, stored.reviewed_by_id),
            (OpportunityStatus.REJECTED, 0, self.moderator.id),
        )
        # El retorn i el rebuig es registren al mateix instant.
        self.assertEqual(
            [c.retired_at for c in self.commitments(opportunity_id=opportunity_id)],
            [stored.reviewed_at],
        )
        # Una segona decisió no la troba pendent i no torna a abonar res.
        for decision in ("reject", "approve"):
            with self.subTest(decision=decision):
                self.conflict(self.decide(decision, opportunity_id, actor=self.moderator), NOT_PENDING)
        self.assertEqual(self.balances(self.promoter.id), (30_000, 0))

    def test_without_an_initial_contribution_the_balance_does_not_change(self):
        self.deposit(self.promoter.id, 30_000)
        opportunity_id = self.pending()

        self.decide_ok("reject", opportunity_id)

        self.assertEqual(self.balances(self.promoter.id), (30_000, 0))
        self.assertEqual(self.commitments(opportunity_id=opportunity_id), [])

    def test_a_rejected_proposal_stays_out_of_the_catalog_and_the_promoter_sees_it(self):
        opportunity_id = self.pending()

        self.decide_ok("reject", opportunity_id)

        self.assertNotIn(opportunity_id, self.catalog_ids())
        self.assertEqual(self.anonymous.get(f"/api/opportunities/{opportunity_id}").status_code, 404)
        item = self.my_item(opportunity_id)
        self.assertEqual(
            (item["funding_status"], item["is_public"], item["can_manage"]),
            ("rejected", False, False),
        )

    def test_the_decision_is_final(self):
        """Una rebutjada no es pot editar, cancel·lar ni tornar a revisar: tot respon 409."""
        self.deposit(self.promoter.id, 30_000)
        opportunity_id = self.pending(initial_contribution_cents=10_000)
        self.decide_ok("reject", opportunity_id)
        before = self.review_snapshot(opportunity_id)

        self.assertFalse(self.my_item(opportunity_id)["can_manage"])
        response = self.edit(self.promoter, opportunity_id, {"title": "Una altra proposta"})
        self.assertEqual((response.status_code, response.json()), (409, NOT_MANAGEABLE))
        response = self.promoter.client.post(
            f"/api/opportunities/{opportunity_id}/cancel", headers=self.promoter.headers
        )
        self.assertEqual((response.status_code, response.json()), (409, NOT_MANAGEABLE))
        for decision in ("approve", "reject"):
            with self.subTest(decision=decision):
                self.conflict(self.decide(decision, opportunity_id, actor=self.moderator), NOT_PENDING)

        self.assertEqual(self.review_snapshot(opportunity_id), before)
        self.assertEqual(self.stored(opportunity_id).status, OpportunityStatus.REJECTED)
        # La cancel·lació no torna a abonar l'aportació que el rebuig ja ha retornat.
        self.assertEqual(self.balances(self.promoter.id), (30_000, 0))


class ModerationPanelTest(ReviewTestCase):
    def test_a_resolved_proposal_no_longer_counts_in_the_panel(self):
        for decision in ("approve", "reject"):
            with self.subTest(decision=decision):
                opportunity_id = self.pending()
                summary = self.moderator.client.get(SUMMARY_URL).json()
                self.assertEqual(summary["pending_review_count"], 1)
                self.assertEqual(
                    [item["opportunity_id"] for item in summary["activities"]], [opportunity_id]
                )
                self.assertTrue(
                    self.moderator.client.get("/api/auth/me").json()["has_pending_moderation"]
                )

                self.decide_ok(decision, opportunity_id)

                summary = self.moderator.client.get(SUMMARY_URL).json()
                self.assertEqual(
                    (summary["pending_review_count"], summary["activities"]), (0, [])
                )
                self.assertFalse(
                    self.moderator.client.get("/api/auth/me").json()["has_pending_moderation"]
                )


class VersionTest(ReviewTestCase):
    def test_an_edit_after_reading_the_proposal_is_a_conflict(self):
        opportunity_id = self.pending()
        self.assertEqual(self.pending_list()[0]["version"], 1)
        self.edit_ok(opportunity_id, {"title": "Proposta revisada"})
        before = self.review_snapshot(opportunity_id)

        for decision in ("approve", "reject"):
            with self.subTest(decision=decision):
                self.conflict(self.decide(decision, opportunity_id, actor=self.moderator), CHANGED)

        self.assertEqual(self.review_snapshot(opportunity_id), before)
        # La llista ja porta la versió nova, i amb ella la decisió es registra.
        (item,) = self.pending_list()
        self.assertEqual((item["title"], item["version"]), ("Proposta revisada", 2))
        self.decide_ok("approve", opportunity_id, version=2)

    def test_every_real_change_increases_the_version(self):
        self.deposit(self.promoter.id, 30_000)
        opportunity_id = self.pending()

        self.edit_ok(opportunity_id, {"description": "Una altra descripció."})
        self.assertEqual(self.stored(opportunity_id).version, 2)
        self.edit_ok(opportunity_id, {}, images=[PNG_IMAGE])
        self.assertEqual(self.stored(opportunity_id).version, 3)
        self.edit_ok(opportunity_id, {"initial_contribution_cents": 10_000})
        self.assertEqual(self.stored(opportunity_id).version, 4)

    def test_saving_without_changes_keeps_the_version(self):
        opportunity_id = self.pending()
        title = self.stored(opportunity_id).title

        self.edit_ok(opportunity_id, {"title": title})

        self.assertEqual(self.stored(opportunity_id).version, 1)
        self.decide_ok("approve", opportunity_id, version=1)

    def test_a_cancelled_proposal_is_not_pending_even_if_it_also_changed(self):
        self.deposit(self.promoter.id, 30_000)
        opportunity_id = self.pending(initial_contribution_cents=10_000)
        self.edit_ok(opportunity_id, {"title": "Proposta revisada"})
        response = self.promoter.client.post(
            f"/api/opportunities/{opportunity_id}/cancel", headers=self.promoter.headers
        )
        self.assertEqual(response.status_code, 200, response.text)

        for decision in ("approve", "reject"):
            with self.subTest(decision=decision):
                self.conflict(self.decide(decision, opportunity_id, actor=self.moderator), NOT_PENDING)

        # Es conserva la cancel·lació, que ja havia retornat l'aportació una sola vegada.
        stored = self.stored(opportunity_id)
        self.assertEqual((stored.status, stored.reviewed_by_id), (OpportunityStatus.CANCELLED, None))
        self.assertEqual(self.balances(self.promoter.id), (30_000, 0))

    def test_a_changed_version_is_reported_before_the_deadline(self):
        """El promotor pot haver allargat el termini: primer cal revisar les dades noves."""
        opportunity_id = self.pending()
        self.edit_ok(opportunity_id, {"title": "Proposta revisada"})
        self.expire(opportunity_id)

        self.conflict(self.decide("approve", opportunity_id, actor=self.moderator), CHANGED)
        self.conflict(self.decide("approve", opportunity_id, 2, actor=self.moderator), DEADLINE_PASSED)


class DecisionRequestTest(ReviewTestCase):
    def test_unknown_opportunities_are_not_found(self):
        for decision in ("approve", "reject"):
            with self.subTest(decision=decision):
                response = self.decide(decision, 2_000_000_000, actor=self.moderator)
                self.assertEqual((response.status_code, response.json()), (404, NOT_FOUND))

    def test_invalid_bodies_change_nothing(self):
        opportunity_id = self.pending()
        before = self.review_snapshot(opportunity_id)
        url = f"/api/moderation/opportunities/{opportunity_id}/approve"
        for body in (None, {}, {"version": 0}, {"version": "1"}, {"version": 1.5},
                     {"version": True}, {"version": 1, "reason": "x"}):
            with self.subTest(body=body):
                response = self.moderator.client.post(url, json=body)
                self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(self.review_snapshot(opportunity_id), before)

    def test_only_moderators_can_decide(self):
        self.deposit(self.promoter.id, 30_000)
        opportunity_id = self.pending(initial_contribution_cents=10_000)
        before = self.review_snapshot(opportunity_id)

        for decision in ("approve", "reject"):
            with self.subTest(decision=decision):
                response = self.decide(decision, opportunity_id, client=self.anonymous)
                self.assertEqual((response.status_code, response.json()), (401, UNAUTHORIZED))
                # Tampoc l'entitat que l'ha proposada.
                response = self.decide(decision, opportunity_id, actor=self.promoter)
                self.assertEqual((response.status_code, response.json()), (403, MODERATOR_REQUIRED))

        self.assertEqual(self.review_snapshot(opportunity_id), before)
        self.assertEqual(self.balances(self.promoter.id), (20_000, 10_000))

    def test_a_failure_while_committing_leaves_the_proposal_pending(self):
        self.deposit(self.promoter.id, 30_000)
        opportunity_id = self.pending(initial_contribution_cents=10_000)
        # Disparador diferit: falla al COMMIT, quan l'estat i el saldo ja s'han escrit.
        name = f"fail_review_{opportunity_id}"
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
        before = self.review_snapshot(opportunity_id)
        client = TestClient(app, base_url="https://testserver", raise_server_exceptions=False)

        for decision in ("approve", "reject"):
            with self.subTest(decision=decision):
                response = self.decide(decision, opportunity_id, actor=self.moderator, client=client)
                self.assertEqual(response.status_code, 500)
                self.assertEqual(self.review_snapshot(opportunity_id), before)
        self.assertEqual(self.balances(self.promoter.id), (20_000, 10_000))


class ReviewConcurrencyTest(ReviewTestCase):
    def test_simultaneous_decisions_keep_the_first(self):
        self.deposit(self.promoter.id, 30_000)
        opportunity_id = self.pending(initial_contribution_cents=10_000)
        other = self.new_moderator()

        approval, rejection = self.race(
            opportunity_id,
            lambda client: self.decide("approve", opportunity_id, actor=self.moderator, client=client),
            lambda client: self.decide("reject", opportunity_id, actor=other, client=client),
        )

        self.assertEqual(approval.status_code, 200, approval.text)
        self.conflict(rejection, NOT_PENDING)
        stored = self.stored(opportunity_id)
        self.assertEqual(
            (stored.status, stored.reviewed_by_id), (OpportunityStatus.PUBLISHED, self.moderator.id)
        )
        # El rebuig no ha arribat a retornar l'aportació inicial.
        self.assertEqual(self.balances(self.promoter.id), (20_000, 10_000))

    def test_two_simultaneous_rejections_return_the_contribution_once(self):
        self.deposit(self.promoter.id, 30_000)
        opportunity_id = self.pending(initial_contribution_cents=10_000)

        first, second = self.race(
            opportunity_id,
            lambda client: self.decide("reject", opportunity_id, actor=self.moderator, client=client),
            lambda client: self.decide("reject", opportunity_id, actor=self.moderator, client=client),
        )

        self.assertEqual(first.status_code, 200, first.text)
        self.conflict(second, NOT_PENDING)
        self.assertEqual(self.balances(self.promoter.id), (30_000, 0))

    def test_an_edit_that_arrives_first_turns_the_decision_into_a_conflict(self):
        opportunity_id = self.pending()

        edit, approval = self.race(
            opportunity_id,
            lambda client: self.edit(self.promoter, opportunity_id, {"title": "Nova"}, client=client),
            lambda client: self.decide("approve", opportunity_id, actor=self.moderator, client=client),
        )

        self.assertEqual(edit.status_code, 200, edit.text)
        self.conflict(approval, CHANGED)
        self.assertEqual(self.stored(opportunity_id).status, OpportunityStatus.DRAFT)

    def test_a_rejection_that_arrives_first_blocks_the_edit(self):
        opportunity_id = self.pending()

        rejection, edit = self.race(
            opportunity_id,
            lambda client: self.decide("reject", opportunity_id, actor=self.moderator, client=client),
            lambda client: self.edit(self.promoter, opportunity_id, {"title": "Nova"}, client=client),
        )

        self.assertEqual(rejection.status_code, 200, rejection.text)
        self.assertEqual((edit.status_code, edit.json()), (409, NOT_MANAGEABLE))

    def test_a_cancellation_that_arrives_first_is_kept(self):
        self.deposit(self.promoter.id, 30_000)
        opportunity_id = self.pending(initial_contribution_cents=10_000)

        cancellation, rejection = self.race(
            opportunity_id,
            lambda client: client.post(
                f"/api/opportunities/{opportunity_id}/cancel", headers=self.promoter.headers
            ),
            lambda client: self.decide("reject", opportunity_id, actor=self.moderator, client=client),
        )

        self.assertEqual(cancellation.status_code, 200, cancellation.text)
        self.conflict(rejection, NOT_PENDING)
        self.assertEqual(self.stored(opportunity_id).status, OpportunityStatus.CANCELLED)
        self.assertEqual(self.balances(self.promoter.id), (30_000, 0))


class ReviewedByTest(ReviewTestCase):
    def test_deleting_the_moderator_keeps_the_decision_and_its_date(self):
        opportunity_id = self.pending()
        self.decide_ok("approve", opportunity_id)
        reviewed_at = self.stored(opportunity_id).reviewed_at

        with self.isolated.begin() as connection:
            connection.execute(text("DELETE FROM users WHERE id = :id"), {"id": self.moderator.id})

        stored = self.stored(opportunity_id)
        self.assertEqual(
            (stored.status, stored.reviewed_by_id, stored.reviewed_at),
            (OpportunityStatus.PUBLISHED, None, reviewed_at),
        )


if __name__ == "__main__":
    unittest.main()
