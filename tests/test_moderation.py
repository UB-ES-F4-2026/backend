"""Resum del panell de moderació i condició de moderador (US07.0)."""
import io
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update

from app import moderators
from app.core.moderation import (
    ModerationActivity,
    activity_of,
    failed_campaign,
    pending_acquisition,
    pending_activity,
    pending_review,
)
from app.models.opportunity import Opportunity, OpportunityStatus, OpportunityType
from app.models.user import User
from tests.integration_support import UNAUTHORIZED, Actor, IntegrationTestCase

URL = "/api/moderation/summary"
MODERATOR_REQUIRED = {"detail": "Moderator required"}
EMPTY_SUMMARY = {
    "pending_review_count": 0,
    "pending_acquisitions_count": 0,
    "failed_campaigns_count": 0,
    "activities": [],
}


class ModerationTestCase(IntegrationTestCase):
    """Cada prova comença sense cap tasca de moderació pendent."""

    database_prefix = "moderation_test_"

    def setUp(self):
        super().setUp()
        # La base de dades és de la classe: les oportunitats de les proves anteriors
        # es rebutgen perquè no comptin en aquesta.
        with self.Session() as db:
            db.execute(
                update(Opportunity).values(status=OpportunityStatus.REJECTED, date_closed=None)
            )
            db.commit()
        self.promoter = self.new_actor(promoter=True)
        self.moderator = self.new_moderator()

    def new_moderator(self) -> Actor:
        actor = self.new_actor()
        self.set_moderator(actor.email, True)
        return actor

    def set_moderator(self, email: str, is_moderator: bool) -> None:
        with self.Session() as db:
            self.assertTrue(moderators.set_moderator(db, email, is_moderator))
            db.commit()

    def summary(self, actor: Actor | None = None) -> dict:
        response = (actor or self.moderator).client.get(URL)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def change(self, opportunity_id: int, **changes) -> None:
        with self.Session() as db:
            opportunity = db.get(Opportunity, opportunity_id)
            for field, value in changes.items():
                setattr(opportunity, field, value)
            db.commit()

    def pending_review(self, **changes) -> int:
        return self.create_opportunity(self.promoter, **changes)["id"]

    def in_funding(self, **changes) -> int:
        return self.create_opportunity(self.promoter, publish=True, **changes)["id"]

    def funded(self, **changes) -> int:
        opportunity = self.create_opportunity(self.promoter, publish=True, **changes)
        investor = self.new_actor(available_cents=opportunity["target_amount_cents"])
        response = self.commit(investor, opportunity["id"], opportunity["target_amount_cents"])
        self.assertEqual(response.status_code, 201, response.text)
        return opportunity["id"]

    def expired(self, **changes) -> int:
        opportunity_id = self.in_funding(**changes)
        self.change(opportunity_id, deadline=datetime.now(UTC) - timedelta(days=1))
        return opportunity_id


class ModerationSummaryTest(ModerationTestCase):
    # --- Autorització ---------------------------------------------------------------

    def test_the_summary_requires_a_session(self):
        self.pending_review()

        response = self.anonymous.get(URL)

        self.assertEqual((response.status_code, response.json()), (401, UNAUTHORIZED))

    def test_users_who_are_not_moderators_are_forbidden(self):
        self.pending_review()
        for name, actor in (("investor", self.new_actor()), ("promoter", self.promoter)):
            with self.subTest(account=name):
                response = actor.client.get(URL)

                self.assertEqual(
                    (response.status_code, response.json()), (403, MODERATOR_REQUIRED)
                )

    def test_a_revoked_moderator_loses_access(self):
        self.set_moderator(self.moderator.email, False)

        response = self.moderator.client.get(URL)

        self.assertEqual((response.status_code, response.json()), (403, MODERATOR_REQUIRED))

    def test_a_moderator_who_is_also_a_promoter_can_access(self):
        self.set_moderator(self.promoter.email, True)

        self.assertEqual(self.summary(self.promoter), EMPTY_SUMMARY)

    # --- Recomptes ------------------------------------------------------------------

    def test_without_pending_tasks_every_count_is_zero(self):
        response = self.moderator.client.get(URL)

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json(), EMPTY_SUMMARY)
        self.assertEqual(response.headers["cache-control"], "no-store")

    def test_opportunities_without_pending_tasks_are_not_counted(self):
        self.in_funding()
        closed = self.in_funding()
        self.change(closed, status=OpportunityStatus.CLOSED, date_closed=datetime.now(UTC))
        rejected = self.pending_review()
        self.change(rejected, status=OpportunityStatus.REJECTED)

        self.assertEqual(self.summary(), EMPTY_SUMMARY)

    def test_each_section_counts_its_own_opportunities(self):
        reviews = [self.pending_review(), self.pending_review()]
        acquisition = self.funded()
        failed = self.expired()
        self.in_funding()

        body = self.summary()

        self.assertEqual(
            (
                body["pending_review_count"],
                body["pending_acquisitions_count"],
                body["failed_campaigns_count"],
            ),
            (2, 1, 1),
        )
        self.assertEqual(
            {item["opportunity_id"]: item["activity_type"] for item in body["activities"]},
            {
                reviews[0]: "pending_review",
                reviews[1]: "pending_review",
                acquisition: "pending_acquisition",
                failed: "failed_campaign",
            },
        )

    def test_counts_match_the_unified_list(self):
        self.pending_review()
        self.funded()
        self.funded()
        self.expired()

        body = self.summary()

        listed = [item["activity_type"] for item in body["activities"]]
        self.assertEqual(body["pending_review_count"], listed.count("pending_review"))
        self.assertEqual(body["pending_acquisitions_count"], listed.count("pending_acquisition"))
        self.assertEqual(body["failed_campaigns_count"], listed.count("failed_campaign"))
        self.assertEqual(len(listed), 4)

    # --- Categories -----------------------------------------------------------------

    def test_a_pending_review_past_its_deadline_is_still_pending_review(self):
        opportunity_id = self.pending_review()
        self.change(opportunity_id, deadline=datetime.now(UTC) - timedelta(days=1))

        (item,) = self.summary()["activities"]

        self.assertEqual(
            (item["opportunity_id"], item["activity_type"]), (opportunity_id, "pending_review")
        )

    def test_a_funded_opportunity_past_its_deadline_is_a_pending_acquisition(self):
        opportunity_id = self.funded()
        self.change(opportunity_id, deadline=datetime.now(UTC) - timedelta(days=1))

        (item,) = self.summary()["activities"]

        self.assertEqual(
            (item["opportunity_id"], item["activity_type"]),
            (opportunity_id, "pending_acquisition"),
        )

    def test_an_opportunity_whose_deadline_is_now_has_failed(self):
        opportunity_id = self.in_funding()
        self.change(opportunity_id, deadline=datetime.now(UTC))

        (item,) = self.summary()["activities"]

        self.assertEqual(
            (item["opportunity_id"], item["activity_type"]), (opportunity_id, "failed_campaign")
        )

    def test_the_sql_filters_agree_with_the_funding_status(self):
        now = datetime.now(UTC)
        expected = {
            self.pending_review(): ModerationActivity.PENDING_REVIEW,
            self.funded(): ModerationActivity.PENDING_ACQUISITION,
            self.expired(): ModerationActivity.FAILED_CAMPAIGN,
            self.in_funding(): None,
        }
        filters = {
            ModerationActivity.PENDING_REVIEW: pending_review(),
            ModerationActivity.PENDING_ACQUISITION: pending_acquisition(),
            ModerationActivity.FAILED_CAMPAIGN: failed_campaign(now),
        }
        with self.Session() as db:
            for opportunity_id, activity in expected.items():
                with self.subTest(activity=activity):
                    opportunity = db.get(Opportunity, opportunity_id)
                    self.assertEqual(activity_of(opportunity, now), activity)
                    matching = {
                        name
                        for name, condition in filters.items()
                        if db.scalar(
                            select(Opportunity.id).where(
                                Opportunity.id == opportunity_id, condition
                            )
                        )
                    }
                    self.assertEqual(matching, {activity} if activity else set())
                    self.assertEqual(
                        db.scalar(
                            select(Opportunity.id).where(
                                Opportunity.id == opportunity_id, pending_activity(now)
                            )
                        ),
                        opportunity_id if activity else None,
                    )

    # --- Llista d'activitats --------------------------------------------------------

    def test_each_activity_identifies_the_opportunity_and_the_kind_of_task(self):
        opportunity_id = self.pending_review(title="Piso en Girona")
        equity_id = self.pending_review(title="Expansión de BioPack")
        self.change(equity_id, type=OpportunityType.EQUITY)

        activities = {item["opportunity_id"]: item for item in self.summary()["activities"]}

        self.assertEqual(
            activities[opportunity_id],
            {
                "opportunity_id": opportunity_id,
                "title": "Piso en Girona",
                "opportunity_type": "real_estate",
                "activity_type": "pending_review",
            },
        )
        self.assertEqual(activities[equity_id]["opportunity_type"], "equity")
        self.assertEqual(activities[equity_id]["title"], "Expansión de BioPack")

    def test_activities_of_every_section_are_mixed_by_last_change(self):
        now = datetime.now(UTC)
        oldest = self.pending_review()
        middle = self.funded()
        newest = self.expired()
        another = self.pending_review()
        for days, opportunity_id in enumerate((newest, another, middle, oldest)):
            self.change(opportunity_id, updated_at=now - timedelta(days=days))

        activities = self.summary()["activities"]

        self.assertEqual(
            [(item["opportunity_id"], item["activity_type"]) for item in activities],
            [
                (newest, "failed_campaign"),
                (another, "pending_review"),
                (middle, "pending_acquisition"),
                (oldest, "pending_review"),
            ],
        )


class ModeratorIdentityTest(ModerationTestCase):
    def me(self, actor: Actor) -> dict:
        response = actor.client.get("/api/auth/me")
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_a_new_account_is_not_a_moderator(self):
        email = f"nou.{self.promoter.id}@example.com"
        client = self.new_client()

        registered = self.register(client, email)
        logged_in = client.post("/api/auth/login", json={"email": email, "password": "correct-horse"})

        self.assertEqual(registered.status_code, 201, registered.text)
        self.assertIs(registered.json()["is_moderator"], False)
        self.assertIs(logged_in.json()["is_moderator"], False)
        me = client.get("/api/auth/me").json()
        self.assertIs(me["is_moderator"], False)
        self.assertIs(me["has_pending_moderation"], False)

    def test_registration_cannot_grant_the_moderator_condition(self):
        email = f"intrus.{self.promoter.id}@example.com"

        response = self.register(self.new_client(), email, is_moderator=True)

        self.assertEqual(response.status_code, 201, response.text)
        self.assertIs(response.json()["is_moderator"], False)
        with self.Session() as db:
            self.assertFalse(db.scalar(select(User.is_moderator).where(User.email == email)))

    def test_a_moderator_is_identified_at_login_and_in_me(self):
        client, _ = self.log_in(self.moderator.email)

        login = client.post(
            "/api/auth/login", json={"email": self.moderator.email, "password": "correct-horse"}
        )

        self.assertIs(login.json()["is_moderator"], True)
        self.assertIs(self.me(self.moderator)["is_moderator"], True)

    def test_the_indicator_is_on_only_while_there_are_pending_activities(self):
        self.assertIs(self.me(self.moderator)["has_pending_moderation"], False)

        self.in_funding()
        self.assertIs(self.me(self.moderator)["has_pending_moderation"], False)

        for create in (self.pending_review, self.funded, self.expired):
            with self.subTest(section=create.__name__):
                opportunity_id = create()
                self.assertIs(self.me(self.moderator)["has_pending_moderation"], True)
                self.change(opportunity_id, status=OpportunityStatus.REJECTED)
                self.assertIs(self.me(self.moderator)["has_pending_moderation"], False)

    def test_the_indicator_is_always_off_for_users_who_are_not_moderators(self):
        self.pending_review()
        investor = self.new_actor()

        for actor in (investor, self.promoter):
            me = self.me(actor)
            self.assertIs(me["is_moderator"], False)
            self.assertIs(me["has_pending_moderation"], False)

    def test_me_keeps_the_entity_data_of_a_moderator_who_is_also_a_promoter(self):
        self.set_moderator(self.promoter.email, True)

        me = self.me(self.promoter)

        self.assertIs(me["is_moderator"], True)
        self.assertIs(me["is_promoter"], True)
        self.assertIsNotNone(me["entity"]["legal_name"])


class ModeratorsCommandTest(ModerationTestCase):
    def run_command(self, *argv: str) -> tuple[int, str, str]:
        output, errors = io.StringIO(), io.StringIO()
        with redirect_stdout(output), redirect_stderr(errors):
            code = moderators.main(list(argv), session_factory=self.Session)
        return code, output.getvalue(), errors.getvalue()

    def is_moderator(self, email: str) -> bool:
        with self.Session() as db:
            return db.scalar(select(User.is_moderator).where(User.email == email))

    def test_grant_and_revoke_change_the_stored_condition(self):
        user = self.new_actor()

        code, output, _ = self.run_command("grant", user.email)
        self.assertEqual(code, 0)
        self.assertIn(user.email, output)
        self.assertTrue(self.is_moderator(user.email))
        self.assertEqual(user.client.get(URL).status_code, 200)

        code, _, _ = self.run_command("revoke", user.email)
        self.assertEqual(code, 0)
        self.assertFalse(self.is_moderator(user.email))
        self.assertEqual(user.client.get(URL).status_code, 403)

    def test_granting_twice_is_harmless(self):
        user = self.new_actor()

        self.assertEqual(self.run_command("grant", user.email)[0], 0)
        self.assertEqual(self.run_command("grant", user.email)[0], 0)

        self.assertTrue(self.is_moderator(user.email))

    def test_the_email_is_matched_ignoring_case_and_surrounding_spaces(self):
        user = self.new_actor()

        code, _, _ = self.run_command("grant", f"  {user.email.upper()} ")

        self.assertEqual(code, 0)
        self.assertTrue(self.is_moderator(user.email))

    def test_an_unknown_email_fails_without_changing_anything(self):
        with self.Session() as db:
            before = moderators.moderator_emails(db)

        code, output, errors = self.run_command("grant", "ningu@example.com")

        self.assertEqual(code, 1)
        self.assertEqual(output, "")
        self.assertIn("ningu@example.com", errors)
        with self.Session() as db:
            self.assertEqual(moderators.moderator_emails(db), before)

    def test_list_prints_only_the_moderators(self):
        other = self.new_actor()

        code, output, _ = self.run_command("list")

        self.assertEqual(code, 0)
        self.assertIn(self.moderator.email, output.splitlines())
        self.assertNotIn(other.email, output.splitlines())


if __name__ == "__main__":
    unittest.main()
