"""Consultar i llegir les notificacions de l'usuari autenticat (US05.3)."""
import unittest
from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from app.core.announcements import PREVIEW_LENGTH, message_preview
from app.models.announcement import Announcement
from app.models.notification import Notification
from app.models.opportunity import Opportunity, OpportunityStatus
from tests.integration_support import UNAUTHORIZED, Actor, IntegrationTestCase

URL = "/api/me/notifications"
NOT_FOUND = {"detail": "Notification not found"}
MESSAGE = "Las obras de rehabilitación han comenzado. Os informaremos de los próximos avances."


class MessagePreviewTest(unittest.TestCase):
    def test_a_short_message_is_its_own_preview(self):
        self.assertEqual(message_preview("Hemos completado la primera fase."), "Hemos completado la primera fase.")

    def test_line_breaks_and_repeated_spaces_become_single_spaces(self):
        self.assertEqual(message_preview("Primera línea.\n\n  Segunda\tlínea."), "Primera línea. Segunda línea.")

    def test_a_message_of_exactly_the_limit_is_not_cut(self):
        message = "a" * PREVIEW_LENGTH

        self.assertEqual(message_preview(message), message)

    def test_a_long_message_is_cut_and_ends_with_an_ellipsis(self):
        preview = message_preview("palabra " * 100)

        self.assertTrue(preview.endswith("…"))
        self.assertLessEqual(len(preview), PREVIEW_LENGTH + 1)
        self.assertFalse(preview[:-1].endswith(" "))
        self.assertTrue(("palabra " * 100).startswith(preview[:-1]))


class NotificationsTest(IntegrationTestCase):
    database_prefix = "notifications_test_"

    def setUp(self):
        super().setUp()
        self.promoter = self.new_actor(promoter=True)
        self.opportunity = self.create_opportunity(self.promoter, publish=True)
        self.investor = self.new_investor()

    # --- Suport ---------------------------------------------------------------------

    def new_investor(self, opportunity_id: int | None = None) -> Actor:
        actor = self.new_actor(available_cents=100_000)
        response = self.commit(actor, opportunity_id or self.opportunity["id"], 5_000)
        self.assertEqual(response.status_code, 201, response.text)
        return actor

    def publish_announcement(
        self,
        opportunity_id: int | None = None,
        *,
        title: str = "Avance de las obras",
        message: str = MESSAGE,
        days_ago: int | None = None,
        promoter: Actor | None = None,
    ) -> int:
        """Publica per la ruta real; `days_ago` en mou la data, que no es pot triar per l'API."""
        response = (promoter or self.promoter).client.post(
            f"/api/opportunities/{opportunity_id or self.opportunity['id']}/announcements",
            json={"title": title, "message": message},
        )
        self.assertEqual(response.status_code, 201, response.text)
        announcement_id = response.json()["id"]
        if days_ago is not None:
            with self.Session() as db:
                announcement = db.get(Announcement, announcement_id)
                announcement.published_at = datetime.now(UTC) - timedelta(days=days_ago)
                db.commit()
        return announcement_id

    def listed(self, actor: Actor) -> dict:
        response = actor.client.get(URL)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def notification_id(self, actor: Actor, announcement_id: int) -> int:
        with self.Session() as db:
            return db.scalar(
                select(Notification.id).where(
                    Notification.user_id == actor.id,
                    Notification.announcement_id == announcement_id,
                )
            )

    def read_at(self, notification_id: int) -> datetime | None:
        with self.Session() as db:
            return db.get(Notification, notification_id).read_at

    # --- Llista ---------------------------------------------------------------------

    def test_a_user_without_notifications_gets_an_empty_list(self):
        response = self.investor.client.get(URL)

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json(), {"unread_count": 0, "notifications": []})
        self.assertEqual(response.headers["cache-control"], "no-store")

    def test_a_published_announcement_is_listed_with_opportunity_date_and_preview(self):
        announcement_id = self.publish_announcement()

        body = self.listed(self.investor)

        self.assertEqual(body["unread_count"], 1)
        (item,) = body["notifications"]
        with self.Session() as db:
            published_at = db.get(Announcement, announcement_id).published_at
        self.assertEqual(datetime.fromisoformat(item.pop("published_at")), published_at)
        self.assertEqual(
            item,
            {
                "id": self.notification_id(self.investor, announcement_id),
                "opportunity_id": self.opportunity["id"],
                "opportunity_title": self.opportunity["title"],
                "title": "Avance de las obras",
                "preview": MESSAGE,
                "type": "announcement",
                "amount_cents": None,
                "is_read": False,
            },
        )

    def test_the_list_carries_a_preview_instead_of_the_whole_message(self):
        message = "Detalle de la obra. " * 50
        self.publish_announcement(message=message)

        (item,) = self.listed(self.investor)["notifications"]

        self.assertNotIn("message", item)
        self.assertEqual(item["preview"], message_preview(message))
        self.assertTrue(item["preview"].endswith("…"))

    def test_notifications_of_every_investment_share_one_list_from_newest_to_oldest(self):
        other_promoter = self.new_actor(promoter=True)
        other = self.create_opportunity(other_promoter, publish=True, title="Expansión de BioPack")
        self.assertEqual(self.commit(self.investor, other["id"], 5_000).status_code, 201)

        oldest = self.publish_announcement(title="Primera", days_ago=10)
        newest = self.publish_announcement(other["id"], title="Tercera", promoter=other_promoter)
        middle = self.publish_announcement(title="Segunda", days_ago=5)

        items = self.listed(self.investor)["notifications"]

        self.assertEqual([item["title"] for item in items], ["Tercera", "Segunda", "Primera"])
        self.assertEqual(
            [item["opportunity_title"] for item in items],
            ["Expansión de BioPack", self.opportunity["title"], self.opportunity["title"]],
        )
        self.assertEqual(
            [item["id"] for item in items],
            [self.notification_id(self.investor, item) for item in (newest, middle, oldest)],
        )

    def test_announcements_published_at_the_same_moment_keep_a_stable_order(self):
        first = self.publish_announcement(title="Primera")
        second = self.publish_announcement(title="Segunda")
        moment = datetime.now(UTC)
        with self.Session() as db:
            for announcement_id in (first, second):
                db.get(Announcement, announcement_id).published_at = moment
            db.commit()

        items = self.listed(self.investor)["notifications"]

        self.assertEqual([item["title"] for item in items], ["Segunda", "Primera"])

    def test_listing_does_not_mark_notifications_as_read(self):
        announcement_id = self.publish_announcement()

        self.listed(self.investor)
        body = self.listed(self.investor)

        self.assertEqual(body["unread_count"], 1)
        self.assertIsNone(self.read_at(self.notification_id(self.investor, announcement_id)))

    # --- Detall i estat de lectura --------------------------------------------------

    def test_opening_a_notification_returns_the_whole_announcement_and_marks_it_as_read(self):
        message = "Detalle de la obra. " * 50
        announcement_id = self.publish_announcement(message=message)
        notification_id = self.notification_id(self.investor, announcement_id)
        before = datetime.now(UTC)

        response = self.investor.client.get(f"{URL}/{notification_id}")

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers["cache-control"], "no-store")
        body = response.json()
        with self.Session() as db:
            published_at = db.get(Announcement, announcement_id).published_at
        self.assertEqual(datetime.fromisoformat(body.pop("published_at")), published_at)
        self.assertEqual(
            body,
            {
                "id": notification_id,
                "opportunity_id": self.opportunity["id"],
                "opportunity_title": self.opportunity["title"],
                "title": "Avance de las obras",
                "message": message.strip(),
                "type": "announcement",
                "amount_cents": None,
                "is_read": True,
            },
        )
        read_at = self.read_at(notification_id)
        self.assertLess(abs(read_at - before), timedelta(minutes=1))

    def test_a_read_notification_stays_in_the_list_in_the_same_position(self):
        older = self.publish_announcement(title="Antigua", days_ago=3)
        self.publish_announcement(title="Reciente")
        notification_id = self.notification_id(self.investor, older)

        self.assertEqual(self.investor.client.get(f"{URL}/{notification_id}").status_code, 200)

        body = self.listed(self.investor)
        self.assertEqual(body["unread_count"], 1)
        self.assertEqual(
            [(item["title"], item["is_read"]) for item in body["notifications"]],
            [("Reciente", False), ("Antigua", True)],
        )

    def test_a_read_notification_can_be_reopened_and_keeps_its_first_reading_time(self):
        notification_id = self.notification_id(self.investor, self.publish_announcement())
        first = self.investor.client.get(f"{URL}/{notification_id}")
        first_read_at = self.read_at(notification_id)

        second = self.investor.client.get(f"{URL}/{notification_id}")

        self.assertEqual(second.status_code, 200, second.text)
        self.assertEqual(second.json(), first.json())
        self.assertEqual(self.read_at(notification_id), first_read_at)
        self.assertEqual(self.listed(self.investor)["unread_count"], 0)

    def test_each_investor_has_their_own_reading_state(self):
        other_investor = self.new_investor()
        announcement_id = self.publish_announcement()

        self.investor.client.get(f"{URL}/{self.notification_id(self.investor, announcement_id)}")

        self.assertEqual(self.listed(self.investor)["unread_count"], 0)
        self.assertEqual(self.listed(other_investor)["unread_count"], 1)

    # --- Privacitat -----------------------------------------------------------------

    def test_notifications_require_a_session(self):
        notification_id = self.notification_id(self.investor, self.publish_announcement())

        for url in (URL, f"{URL}/{notification_id}"):
            with self.subTest(url=url):
                response = self.anonymous.get(url)

                self.assertEqual((response.status_code, response.json()), (401, UNAUTHORIZED))
        self.assertIsNone(self.read_at(notification_id))

    def test_a_user_only_sees_announcements_of_opportunities_they_invested_in(self):
        other_opportunity = self.create_opportunity(self.promoter, publish=True)
        other_investor = self.new_investor(other_opportunity["id"])
        outsider = self.new_actor(available_cents=100_000)
        self.publish_announcement(title="Para la primera")
        self.publish_announcement(other_opportunity["id"], title="Para la segunda")

        self.assertEqual(
            [item["title"] for item in self.listed(self.investor)["notifications"]],
            ["Para la primera"],
        )
        self.assertEqual(
            [item["title"] for item in self.listed(other_investor)["notifications"]],
            ["Para la segunda"],
        )
        self.assertEqual(self.listed(outsider), {"unread_count": 0, "notifications": []})
        # L'entitat que l'ha publicat tampoc la rep com a notificació.
        self.assertEqual(self.listed(self.promoter), {"unread_count": 0, "notifications": []})

    def test_the_notification_of_another_user_is_not_found_and_stays_unread(self):
        notification_id = self.notification_id(self.investor, self.publish_announcement())
        other_investor = self.new_investor()
        outsider = self.new_actor()

        for actor in (other_investor, outsider, self.promoter):
            with self.subTest(actor=actor.email):
                response = actor.client.get(f"{URL}/{notification_id}")

                self.assertEqual((response.status_code, response.json()), (404, NOT_FOUND))
        self.assertIsNone(self.read_at(notification_id))

    def test_an_unknown_notification_is_not_found(self):
        response = self.investor.client.get(f"{URL}/2000000000")

        self.assertEqual((response.status_code, response.json()), (404, NOT_FOUND))

    # --- Canvis posteriors ----------------------------------------------------------

    def test_a_received_notification_survives_retiring_the_commitment(self):
        notification_id = self.notification_id(self.investor, self.publish_announcement())
        commitment_id = self.investor.client.get("/api/me/commitments").json()["commitments"][0]["id"]
        retired = self.investor.client.post(
            f"/api/opportunities/{self.opportunity['id']}/commitments/{commitment_id}/retire"
        )
        self.assertEqual(retired.status_code, 200, retired.text)

        self.assertEqual(len(self.listed(self.investor)["notifications"]), 1)
        self.assertEqual(self.investor.client.get(f"{URL}/{notification_id}").status_code, 200)

    def test_a_received_notification_survives_the_opportunity_leaving_the_catalog(self):
        notification_id = self.notification_id(self.investor, self.publish_announcement())
        with self.Session() as db:
            opportunity = db.get(Opportunity, self.opportunity["id"])
            opportunity.status = OpportunityStatus.CLOSED
            opportunity.date_closed = datetime.now(UTC)
            db.commit()

        self.assertEqual(len(self.listed(self.investor)["notifications"]), 1)
        response = self.investor.client.get(f"{URL}/{notification_id}")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["opportunity_title"], self.opportunity["title"])


if __name__ == "__main__":
    unittest.main()
