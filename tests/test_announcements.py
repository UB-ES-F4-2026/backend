"""Publicar una novetat d'una oportunitat i notificar-ne els inversors (US06.3)."""
import unittest
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

from sqlalchemy import func, select

from app.core import announcements
from app.models.announcement import MESSAGE_MAX_LENGTH, TITLE_MAX_LENGTH, Announcement
from app.models.notification import Notification
from app.models.opportunity import Opportunity, OpportunityStatus
from tests.integration_support import UNAUTHORIZED, Actor, IntegrationTestCase

BODY = {
    "title": "Avance de las obras",
    "message": "Las obras de rehabilitación han comenzado. Os informaremos de los próximos avances.",
}
PROMOTER_REQUIRED = {"detail": "A promoting entity is required"}
NOT_FOUND = {"detail": "Opportunity not found"}
NOT_ACCEPTED = {"detail": "Opportunity does not accept announcements"}


class PublishAnnouncementTest(IntegrationTestCase):
    database_prefix = "announcements_test_"

    def setUp(self):
        super().setUp()
        self.promoter = self.new_actor(promoter=True, available_cents=50_000)
        self.opportunity_id = self.create_opportunity(self.promoter, publish=True)["id"]
        # La base de dades és de la classe: els recomptes es comparen amb l'inici de la prova.
        self.announcements_before = self.count(Announcement)
        self.notifications_before = self.count(Notification)

    # --- Suport ---------------------------------------------------------------------

    @staticmethod
    def url(opportunity_id: int) -> str:
        return f"/api/opportunities/{opportunity_id}/announcements"

    def publish_announcement(self, actor: Actor | None = None, opportunity_id=None, **changes):
        body = {**BODY, **changes}
        client = (actor or self.promoter).client
        return client.post(self.url(opportunity_id or self.opportunity_id), json=body)

    def count(self, model) -> int:
        with self.Session() as db:
            return db.scalar(select(func.count()).select_from(model))

    def assert_nothing_published(self):
        self.assertEqual(self.count(Announcement), self.announcements_before)
        self.assertEqual(self.count(Notification), self.notifications_before)

    def notifications_of(self, announcement_id: int) -> dict[int, datetime | None]:
        """Destinataris de la novetat, cadascun amb el seu moment de lectura."""
        with self.Session() as db:
            rows = db.execute(
                select(Notification.user_id, Notification.read_at).where(
                    Notification.announcement_id == announcement_id
                )
            ).all()
        recipients = {user_id: read_at for user_id, read_at in rows}
        self.assertEqual(len(recipients), len(rows), "Hi ha notificacions duplicades")
        return recipients

    def investor(self, amount_cents: int = 5_000, opportunity_id: int | None = None) -> Actor:
        actor = self.new_actor(available_cents=100_000)
        response = self.commit(actor, opportunity_id or self.opportunity_id, amount_cents)
        self.assertEqual(response.status_code, 201, response.text)
        return actor

    def change_opportunity(self, opportunity_id: int | None = None, **changes) -> None:
        with self.Session() as db:
            opportunity = db.get(Opportunity, opportunity_id or self.opportunity_id)
            for field, value in changes.items():
                setattr(opportunity, field, value)
            db.commit()

    def my_opportunity(self, actor: Actor, opportunity_id: int) -> dict:
        response = actor.client.get("/api/me/opportunities")
        self.assertEqual(response.status_code, 200, response.text)
        return next(item for item in response.json()["opportunities"] if item["id"] == opportunity_id)

    # --- Publicació -----------------------------------------------------------------

    def test_publishing_returns_the_announcement_with_its_publication_date(self):
        before = datetime.now(UTC)

        response = self.publish_announcement()

        self.assertEqual(response.status_code, 201, response.text)
        self.assertEqual(response.headers["cache-control"], "no-store")
        body = response.json()
        self.assertEqual(set(body), {"id", "opportunity_id", "title", "message", "published_at"})
        self.assertEqual(body["opportunity_id"], self.opportunity_id)
        self.assertEqual(body["title"], BODY["title"])
        self.assertEqual(body["message"], BODY["message"])
        published_at = datetime.fromisoformat(body["published_at"])
        self.assertLess(abs(published_at - before), timedelta(minutes=1))
        with self.Session() as db:
            stored = db.get(Announcement, body["id"])
            self.assertEqual(
                (stored.opportunity_id, stored.title, stored.message, stored.published_at),
                (self.opportunity_id, BODY["title"], BODY["message"], published_at),
            )

    def test_surrounding_whitespace_is_removed_before_storing(self):
        response = self.publish_announcement(title="  Avance  ", message="\n Empiezan las obras.\t")

        self.assertEqual(response.status_code, 201, response.text)
        self.assertEqual(
            (response.json()["title"], response.json()["message"]),
            ("Avance", "Empiezan las obras."),
        )

    def test_texts_at_the_maximum_length_are_accepted(self):
        response = self.publish_announcement(
            title="t" * TITLE_MAX_LENGTH, message="m" * MESSAGE_MAX_LENGTH
        )

        self.assertEqual(response.status_code, 201, response.text)

    def test_several_announcements_can_be_published_on_the_same_opportunity(self):
        investor = self.investor()

        first = self.publish_announcement().json()["id"]
        second = self.publish_announcement(title="Segunda novedad").json()["id"]

        self.assertNotEqual(first, second)
        self.assertEqual(list(self.notifications_of(first)), [investor.id])
        self.assertEqual(list(self.notifications_of(second)), [investor.id])

    # --- Validació ------------------------------------------------------------------

    def test_empty_or_blank_fields_are_rejected_and_nobody_is_notified(self):
        self.investor()
        for field in ("title", "message"):
            for value in ("", " ", "   ", "\n\t ", None):
                with self.subTest(field=field, value=value):
                    response = self.publish_announcement(**{field: value})

                    self.assertEqual(response.status_code, 422, response.text)
                    self.assertEqual(response.json()["detail"][0]["loc"], ["body", field])
        self.assert_nothing_published()

    def test_missing_fields_are_rejected(self):
        self.investor()
        for field in ("title", "message"):
            with self.subTest(field=field):
                body = {key: value for key, value in BODY.items() if key != field}

                response = self.promoter.client.post(self.url(self.opportunity_id), json=body)

                self.assertEqual(response.status_code, 422, response.text)
                self.assertEqual(response.json()["detail"][0]["loc"], ["body", field])
        self.assert_nothing_published()

    def test_both_blank_fields_are_reported_together(self):
        response = self.publish_announcement(title=" ", message="")

        self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(
            sorted(error["loc"][-1] for error in response.json()["detail"]), ["message", "title"]
        )

    def test_texts_over_the_maximum_length_are_rejected(self):
        for field, limit in (("title", TITLE_MAX_LENGTH), ("message", MESSAGE_MAX_LENGTH)):
            with self.subTest(field=field):
                response = self.publish_announcement(**{field: "x" * (limit + 1)})

                self.assertEqual(response.status_code, 422, response.text)
        self.assert_nothing_published()

    # --- Autorització ---------------------------------------------------------------

    def test_publishing_requires_a_session(self):
        self.investor()

        response = self.anonymous.post(self.url(self.opportunity_id), json=BODY)

        self.assertEqual((response.status_code, response.json()), (401, UNAUTHORIZED))
        self.assert_nothing_published()

    def test_a_user_without_promoting_entity_cannot_publish(self):
        investor = self.investor()

        response = self.publish_announcement(investor)

        self.assertEqual((response.status_code, response.json()), (403, PROMOTER_REQUIRED))
        self.assert_nothing_published()

    def test_the_opportunity_of_another_entity_does_not_exist_for_the_promoter(self):
        self.investor()
        other_promoter = self.new_actor(promoter=True)

        response = self.publish_announcement(other_promoter)

        self.assertEqual((response.status_code, response.json()), (404, NOT_FOUND))
        self.assert_nothing_published()

    def test_an_unknown_opportunity_is_not_found(self):
        response = self.publish_announcement(opportunity_id=2_000_000_000)

        self.assertEqual((response.status_code, response.json()), (404, NOT_FOUND))
        self.assert_nothing_published()

    # --- Quines oportunitats admeten novetats ---------------------------------------

    def test_opportunities_that_are_not_published_do_not_accept_announcements(self):
        now = datetime.now(UTC)
        states = {
            "pending_review": {"status": OpportunityStatus.DRAFT, "date_published": None},
            "rejected": {"status": OpportunityStatus.REJECTED},
            "closed": {"status": OpportunityStatus.CLOSED, "date_closed": now},
        }
        for name, changes in states.items():
            with self.subTest(state=name):
                opportunity_id = self.create_opportunity(self.promoter, publish=True)["id"]
                self.investor(opportunity_id=opportunity_id)
                self.change_opportunity(opportunity_id, **changes)

                response = self.publish_announcement(opportunity_id=opportunity_id)

                self.assertEqual((response.status_code, response.json()), (409, NOT_ACCEPTED))
                self.assertFalse(
                    self.my_opportunity(self.promoter, opportunity_id)["can_publish_announcements"]
                )
        self.assert_nothing_published()

    def test_published_opportunities_accept_announcements_in_every_funding_status(self):
        in_funding = self.opportunity_id
        funded = self.create_opportunity(self.promoter, publish=True)["id"]
        self.investor(100_000, funded)
        expired = self.create_opportunity(self.promoter, publish=True)["id"]
        self.change_opportunity(expired, deadline=datetime.now(UTC) - timedelta(days=1))

        for name, opportunity_id in (
            ("in_funding", in_funding), ("funded", funded), ("expired", expired)
        ):
            with self.subTest(state=name):
                item = self.my_opportunity(self.promoter, opportunity_id)
                self.assertEqual(item["funding_status"], name)
                self.assertTrue(item["can_publish_announcements"])

                response = self.publish_announcement(opportunity_id=opportunity_id)

                self.assertEqual(response.status_code, 201, response.text)

    def test_an_opportunity_without_investors_accepts_announcements_and_notifies_nobody(self):
        response = self.publish_announcement()

        self.assertEqual(response.status_code, 201, response.text)
        self.assertEqual(self.notifications_of(response.json()["id"]), {})
        self.assertTrue(
            self.my_opportunity(self.promoter, self.opportunity_id)["can_publish_announcements"]
        )

    # --- Destinataris ---------------------------------------------------------------

    def test_every_investor_gets_one_unread_notification(self):
        investors = [self.investor() for _ in range(3)]

        announcement_id = self.publish_announcement().json()["id"]

        self.assertEqual(
            self.notifications_of(announcement_id),
            {investor.id: None for investor in investors},
        )

    def test_an_investor_with_several_contributions_gets_a_single_notification(self):
        investor = self.investor()
        for _ in range(2):
            self.assertEqual(self.commit(investor, self.opportunity_id, 5_000).status_code, 201)

        announcement_id = self.publish_announcement().json()["id"]

        self.assertEqual(self.notifications_of(announcement_id), {investor.id: None})

    def test_users_who_have_not_invested_in_the_opportunity_are_not_notified(self):
        investor = self.investor()
        other_opportunity = self.create_opportunity(self.promoter, publish=True)["id"]
        self.investor(opportunity_id=other_opportunity)
        self.new_actor(available_cents=100_000)

        announcement_id = self.publish_announcement().json()["id"]

        self.assertEqual(list(self.notifications_of(announcement_id)), [investor.id])

    def test_an_investor_who_retired_every_commitment_is_not_notified(self):
        retired = self.investor()
        partially_retired = self.investor()
        self.assertEqual(self.commit(partially_retired, self.opportunity_id, 5_000).status_code, 201)
        for actor in (retired, partially_retired):
            commitment_id = actor.client.get("/api/me/commitments").json()["commitments"][0]["id"]
            response = actor.client.post(
                f"/api/opportunities/{self.opportunity_id}/commitments/{commitment_id}/retire"
            )
            self.assertEqual(response.status_code, 200, response.text)

        announcement_id = self.publish_announcement().json()["id"]

        self.assertEqual(list(self.notifications_of(announcement_id)), [partially_retired.id])

    def test_the_promoter_is_not_notified_for_their_initial_contribution(self):
        opportunity_id = self.create_opportunity(
            self.promoter, publish=True, initial_contribution_cents=10_000
        )["id"]
        investor = self.investor(opportunity_id=opportunity_id)

        announcement_id = self.publish_announcement(opportunity_id=opportunity_id).json()["id"]

        self.assertEqual(list(self.notifications_of(announcement_id)), [investor.id])

    def test_recipients_are_the_investors_at_publication_time(self):
        early = self.investor()
        announcement_id = self.publish_announcement().json()["id"]

        late = self.investor()
        commitment_id = early.client.get("/api/me/commitments").json()["commitments"][0]["id"]
        retired = early.client.post(
            f"/api/opportunities/{self.opportunity_id}/commitments/{commitment_id}/retire"
        )
        self.assertEqual(retired.status_code, 200, retired.text)

        # Qui inverteix després no rep la novetat anterior; qui es retira la conserva.
        self.assertEqual(list(self.notifications_of(announcement_id)), [early.id])
        self.assertNotIn(late.id, self.notifications_of(announcement_id))

    # --- L'oportunitat no canvia ----------------------------------------------------

    def test_publishing_does_not_change_the_opportunity(self):
        self.investor()

        def snapshot() -> dict:
            with self.Session() as db:
                opportunity = db.get(Opportunity, self.opportunity_id)
                return {
                    column.name: getattr(opportunity, column.name)
                    for column in Opportunity.__table__.columns
                }

        before = snapshot()
        listed_before = self.my_opportunity(self.promoter, self.opportunity_id)

        self.assertEqual(self.publish_announcement().status_code, 201)

        self.assertEqual(snapshot(), before)
        self.assertEqual(self.my_opportunity(self.promoter, self.opportunity_id), listed_before)

    # --- Rollback -------------------------------------------------------------------

    def test_a_failure_while_notifying_leaves_no_announcement_behind(self):
        self.investor()

        with patch.object(announcements, "notify_investors", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                self.publish_announcement()

        self.assert_nothing_published()

    def test_a_failure_after_notifying_leaves_no_partial_notifications(self):
        for _ in range(3):
            self.investor()
        notify = announcements.notify_investors

        def notify_then_fail(db, announcement, opportunity):
            notify(db, announcement, opportunity)
            raise RuntimeError("boom")

        with patch.object(announcements, "notify_investors", side_effect=notify_then_fail):
            with self.assertRaises(RuntimeError):
                self.publish_announcement()

        self.assert_nothing_published()
        # El mateix formulari es pot tornar a enviar i notifica una sola vegada.
        announcement_id = self.publish_announcement().json()["id"]
        self.assertEqual(len(self.notifications_of(announcement_id)), 3)


if __name__ == "__main__":
    unittest.main()
