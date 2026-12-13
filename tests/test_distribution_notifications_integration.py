"""Avisos de repartiment: destinataris, contingut, lectura, rollback i migració (US08.1)."""
from datetime import datetime
from uuid import uuid4

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import event, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.main import app
from app.models.distribution import Distribution
from app.models.notification import Notification
from tests.integration_support import Actor
from tests.test_distributions_integration import DistributionTestCase

URL = "/api/me/notifications"


class NotificationTestCase(DistributionTestCase):
    database_prefix = "distribution_notifications_test_"

    def received(self, actor: Actor) -> dict:
        response = actor.client.get(URL)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def publish_news(self, opportunity_id: int, title: str = "Obras acabadas") -> None:
        response = self.owner.client.post(
            f"/api/opportunities/{opportunity_id}/announcements",
            json={"title": title, "message": "Mensaje de la novedad."},
        )
        self.assertEqual(response.status_code, 201, response.text)


class DistributionNotificationsTest(NotificationTestCase):
    def test_each_investor_is_notified_once_with_their_own_share(self):
        opportunity_id = self.funded()
        title = self.owner.client.get(f"/api/me/opportunities/{opportunity_id}").json()["title"]
        distribution = self.distribute(self.owner, opportunity_id, 10_000).json()["distribution"]

        # El primer té dues aportacions completades i rep un sol avís.
        for actor, amount in ((self.first, 5_000), (self.second, 3_000)):
            body = self.received(actor)
            self.assertEqual(body["unread_count"], 1)
            (item,) = body["notifications"]
            self.assertEqual(
                datetime.fromisoformat(item.pop("published_at")),
                datetime.fromisoformat(distribution["created_at"]),
            )
            self.assertIsInstance(item.pop("id"), int)
            self.assertEqual(
                item,
                {
                    "type": "distribution",
                    "opportunity_id": opportunity_id,
                    "opportunity_title": title,
                    "title": None,
                    "preview": None,
                    "amount_cents": amount,
                    "is_read": False,
                },
            )
        # L'entitat ha rebut la seva part com a inversora, però no es notifica a si mateixa.
        self.assertEqual(self.received(self.owner), {"unread_count": 0, "notifications": []})

    def test_zero_cent_shares_are_not_notified(self):
        opportunity_id = self.funded()
        self.assertEqual(self.distribute(self.owner, opportunity_id, 1).status_code, 201)
        self.assertEqual(
            [item["amount_cents"] for item in self.received(self.first)["notifications"]], [1]
        )
        self.assertEqual(self.received(self.second)["notifications"], [])

    def test_retry_with_the_same_key_does_not_notify_again(self):
        opportunity_id = self.funded()
        key = str(uuid4())
        for _ in range(2):
            response = self.distribute(self.owner, opportunity_id, 10_000, key=key)
            self.assertEqual(response.status_code, 201)
        self.assertEqual(self.received(self.first)["unread_count"], 1)

    def test_news_and_distributions_share_one_list_from_newest_to_oldest(self):
        opportunity_id = self.funded()
        self.publish_news(opportunity_id, "Primera")
        self.distribute(self.owner, opportunity_id, 10_000)
        self.publish_news(opportunity_id, "Segunda")
        self.distribute(self.owner, opportunity_id, 20_000)
        body = self.received(self.first)
        self.assertEqual(body["unread_count"], 4)
        self.assertEqual(
            [
                (item["type"], item["title"], item["preview"], item["amount_cents"])
                for item in body["notifications"]
            ],
            [
                ("distribution", None, None, 10_000),
                ("announcement", "Segunda", "Mensaje de la novedad.", None),
                ("distribution", None, None, 5_000),
                ("announcement", "Primera", "Mensaje de la novedad.", None),
            ],
        )

    def test_opening_it_returns_the_amount_and_marks_only_that_one_as_read(self):
        opportunity_id = self.funded()
        self.publish_news(opportunity_id)
        self.distribute(self.owner, opportunity_id, 10_000)
        item = self.received(self.first)["notifications"][0]

        response = self.first.client.get(f"{URL}/{item['id']}")

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers["cache-control"], "no-store")
        expected = {key: value for key, value in item.items() if key != "preview"}
        self.assertEqual(response.json(), expected | {"message": None, "is_read": True})
        with self.Session() as db:
            read_at = db.get(Notification, item["id"]).read_at
        self.assertIsNotNone(read_at)
        # Reobrir-la no canvia el moment de la primera lectura.
        self.assertEqual(self.first.client.get(f"{URL}/{item['id']}").json(), response.json())
        with self.Session() as db:
            self.assertEqual(db.get(Notification, item["id"]).read_at, read_at)
        body = self.received(self.first)
        self.assertEqual(
            (body["unread_count"], [item["is_read"] for item in body["notifications"]]),
            (1, [True, False]),
        )
        self.assertEqual(self.received(self.second)["unread_count"], 2)

    def test_another_account_cannot_open_it(self):
        opportunity_id = self.funded()
        self.distribute(self.owner, opportunity_id, 10_000)
        notification_id = self.received(self.first)["notifications"][0]["id"]
        for actor in (self.second, self.owner):
            self.assertEqual(actor.client.get(f"{URL}/{notification_id}").status_code, 404)
        self.assertEqual(self.anonymous.get(f"{URL}/{notification_id}").status_code, 401)
        self.assertEqual(self.received(self.first)["unread_count"], 1)

    def test_rejected_and_failed_distributions_notify_nobody(self):
        opportunity_id = self.funded()
        self.assertEqual(self.distribute(self.owner, opportunity_id, 100_001).status_code, 409)
        recipients = set()

        def fail(session):
            recipients.update(
                session.scalars(
                    select(Notification.user_id)
                    .join(Distribution, Distribution.id == Notification.distribution_id)
                    .where(Distribution.opportunity_id == opportunity_id)
                )
            )
            if recipients:
                raise RuntimeError("injected commit failure")

        event.listen(Session, "before_commit", fail)
        try:
            with TestClient(
                app, base_url="https://testserver", raise_server_exceptions=False
            ) as client:
                response = self.distribute(self.owner, opportunity_id, 10_000, client=client)
        finally:
            event.remove(Session, "before_commit", fail)
        self.assertEqual(response.status_code, 500)
        # Els avisos ja s'havien escrit a la transacció que es desfà.
        self.assertEqual(recipients, {self.first.id, self.second.id})
        for actor in (self.first, self.second):
            self.assertEqual(self.received(actor)["notifications"], [])
        self.assertEqual(self.available(), [100_000, 0, 0])


class NotificationMigrationTest(NotificationTestCase):
    def migrate(self, direction: str, revision: str) -> None:
        config = Config("/app/alembic.ini")
        with self.isolated.begin() as connection:
            config.attributes["connection"] = connection
            getattr(command, direction)(config, revision)

    def test_constraints_and_round_trip_keep_news_and_distributions(self):
        opportunity_id = self.funded()
        self.publish_news(opportunity_id)
        self.distribute(self.owner, opportunity_id, 10_000)
        with self.Session() as db:
            stored = list(
                db.scalars(select(Notification).where(Notification.user_id == self.first.id))
            )
        news_id = next(item.announcement_id for item in stored if item.announcement_id)
        distribution_id = next(item.distribution_id for item in stored if item.distribution_id)
        for values in (
            {"user_id": self.owner.id},
            {
                "user_id": self.owner.id,
                "announcement_id": news_id,
                "distribution_id": distribution_id,
            },
            {"user_id": self.first.id, "distribution_id": distribution_id},
        ):
            with self.subTest(values=values), self.Session() as db:
                db.add(Notification(**values))
                with self.assertRaises(IntegrityError):
                    db.commit()

        news = next(
            item
            for item in self.received(self.first)["notifications"]
            if item["type"] == "announcement"
        )
        self.first.client.get(f"{URL}/{news['id']}")
        self.migrate("downgrade", "53b688b51b43")
        self.migrate("upgrade", "head")
        # La novetat conserva l'identificador i l'estat de lectura.
        self.assertEqual(
            self.received(self.first),
            {"unread_count": 0, "notifications": [news | {"is_read": True}]},
        )
        self.assertEqual(len(self.distributions(opportunity_id)), 1)
        self.assertEqual(self.available(), [92_000, 5_000, 3_000])
