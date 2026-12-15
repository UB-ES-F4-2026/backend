"""Model de novetats i notificacions: restriccions, cascades i índexs (US05.3 / US06.3)."""
import unittest

from sqlalchemy import delete, func, inspect, select
from sqlalchemy.exc import IntegrityError

from app.models.announcement import Announcement
from app.models.notification import Notification
from app.models.opportunity import Opportunity
from app.models.user import User
from tests.integration_support import IntegrationTestCase


class AnnouncementModelsTest(IntegrationTestCase):
    database_prefix = "announcement_models_test_"

    def setUp(self):
        super().setUp()
        self.promoter = self.new_actor(promoter=True)
        self.opportunity_id = self.create_opportunity(self.promoter, publish=True)["id"]
        # La base de dades és de la classe: els recomptes es comparen amb l'inici de la prova.
        self.notifications_before = self.count(Notification)

    def add_announcement(self, **changes) -> int:
        values = {
            "opportunity_id": self.opportunity_id,
            "title": "Avance de las obras",
            "message": "Las obras de rehabilitación han comenzado.",
        }
        values.update(changes)
        with self.Session() as db:
            announcement = Announcement(**values)
            db.add(announcement)
            db.commit()
            return announcement.id

    def add_notification(self, user_id: int, announcement_id: int) -> int:
        with self.Session() as db:
            notification = Notification(user_id=user_id, announcement_id=announcement_id)
            db.add(notification)
            db.commit()
            return notification.id

    def count(self, model) -> int:
        with self.Session() as db:
            return db.scalar(select(func.count()).select_from(model))

    def test_announcement_keeps_its_data_and_gets_a_publication_date(self):
        announcement_id = self.add_announcement()

        with self.Session() as db:
            announcement = db.get(Announcement, announcement_id)
            self.assertEqual(announcement.opportunity_id, self.opportunity_id)
            self.assertEqual(announcement.title, "Avance de las obras")
            self.assertEqual(announcement.message, "Las obras de rehabilitación han comenzado.")
            self.assertIsNotNone(announcement.published_at)
            self.assertIsNotNone(announcement.published_at.tzinfo)

    def test_notification_starts_unread(self):
        investor = self.new_actor()
        notification_id = self.add_notification(investor.id, self.add_announcement())

        with self.Session() as db:
            self.assertIsNone(db.get(Notification, notification_id).read_at)

    def test_a_user_gets_a_single_notification_per_announcement(self):
        investor = self.new_actor()
        announcement_id = self.add_announcement()
        self.add_notification(investor.id, announcement_id)

        with self.assertRaises(IntegrityError):
            self.add_notification(investor.id, announcement_id)

        self.assertEqual(self.count(Notification), self.notifications_before + 1)

    def test_the_same_announcement_notifies_several_users_and_a_user_several_announcements(self):
        first, second = self.new_actor(), self.new_actor()
        announcement_id = self.add_announcement()
        other_announcement_id = self.add_announcement(title="Segunda novedad")

        self.add_notification(first.id, announcement_id)
        self.add_notification(second.id, announcement_id)
        self.add_notification(first.id, other_announcement_id)

        self.assertEqual(self.count(Notification), self.notifications_before + 3)

    def test_blank_title_or_message_is_rejected_by_the_database(self):
        for field in ("title", "message"):
            for value in ("", "   ", "\n\t "):
                with self.subTest(field=field, value=value):
                    with self.assertRaises(IntegrityError):
                        self.add_announcement(**{field: value})

    def test_deleting_an_announcement_deletes_its_notifications(self):
        investor = self.new_actor()
        announcement_id = self.add_announcement()
        notification_id = self.add_notification(investor.id, announcement_id)

        with self.Session() as db:
            db.execute(delete(Announcement).where(Announcement.id == announcement_id))
            db.commit()
            self.assertIsNone(db.get(Notification, notification_id))

    def test_deleting_the_opportunity_deletes_announcements_and_notifications(self):
        investor = self.new_actor()
        announcement_id = self.add_announcement()
        notification_id = self.add_notification(investor.id, announcement_id)

        with self.Session() as db:
            db.execute(delete(Opportunity).where(Opportunity.id == self.opportunity_id))
            db.commit()
            self.assertIsNone(db.get(Announcement, announcement_id))
            self.assertIsNone(db.get(Notification, notification_id))

    def test_deleting_the_user_deletes_only_their_notifications(self):
        leaving, staying = self.new_actor(), self.new_actor()
        announcement_id = self.add_announcement()
        deleted_id = self.add_notification(leaving.id, announcement_id)
        kept_id = self.add_notification(staying.id, announcement_id)

        with self.Session() as db:
            db.execute(delete(User).where(User.id == leaving.id))
            db.commit()
            self.assertIsNone(db.get(Notification, deleted_id))
            self.assertIsNotNone(db.get(Notification, kept_id))
            self.assertIsNotNone(db.get(Announcement, announcement_id))

    def test_indexes_cover_ordering_by_date_and_filtering_by_user(self):
        inspector = inspect(self.isolated)
        announcement_indexes = {
            tuple(index["column_names"])
            for index in inspector.get_indexes("opportunity_announcements")
        }
        self.assertIn(("published_at",), announcement_indexes)
        self.assertIn(("opportunity_id",), announcement_indexes)

        # L'índex de la restricció d'unicitat comença per l'usuari.
        unique = {
            constraint["name"]: constraint["column_names"]
            for constraint in inspector.get_unique_constraints("notifications")
        }
        self.assertEqual(
            unique["uq_notifications_user_id_announcement_id"], ["user_id", "announcement_id"]
        )
        self.assertIn(
            ("announcement_id",),
            {tuple(index["column_names"]) for index in inspector.get_indexes("notifications")},
        )


if __name__ == "__main__":
    unittest.main()
