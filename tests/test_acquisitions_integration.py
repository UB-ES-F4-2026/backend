"""Consulta restringida de les adquisicions i del detall existent (US07.2)."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import update

from app import moderators
from app.models.opportunity import Opportunity, OpportunityStatus
from tests.integration_support import IntegrationTestCase

URL = "/api/moderation/acquisitions"
DETAIL = "/api/moderation/opportunities/{}"


class AcquisitionsTest(IntegrationTestCase):
    def setUp(self):
        super().setUp()
        # La llista és global: cada prova comença sense adquisicions pendents.
        with self.Session() as db:
            db.execute(
                update(Opportunity).values(
                    status=OpportunityStatus.REJECTED,
                    date_closed=None,
                    acquisition_completed_at=None,
                )
            )
            db.commit()
        self.owner = self.new_actor(promoter=True)
        self.moderator = self.new_actor()
        with self.Session() as db:
            moderators.set_moderator(db, self.moderator.email, True)
            db.commit()

    def item(
        self,
        *,
        kind="real_estate",
        state=OpportunityStatus.PUBLISHED,
        funded=True,
        completed=False,
        past=False,
    ):
        changes = {}
        if kind == "equity":
            changes.update(
                type=kind,
                real_estate=None,
                business={
                    "sector": "health",
                    "phase": "growth",
                    "pre_investment_valuation_cents": 900_000,
                },
            )
        item = self.create_opportunity(self.owner, publish=True, **changes)
        with self.Session() as db:
            stored = db.get(Opportunity, item["id"])
            stored.status = state
            if state in (OpportunityStatus.DRAFT, OpportunityStatus.REJECTED):
                stored.date_published = None
            stored.committed_cents = stored.target_amount_cents if funded else 99_999
            stored.date_closed = (
                datetime.now(UTC) if state == OpportunityStatus.CLOSED else None
            )
            stored.acquisition_completed_at = datetime.now(UTC) if completed else None
            if past:
                stored.deadline = datetime.now(UTC) - timedelta(days=1)
            db.commit()
        return item["id"]

    def test_authentication_and_moderator_role_are_required_on_both_routes(self):
        for path in (URL, DETAIL.format(1)):
            for headers in ({}, {"Cookie": "session=invalid"}):
                self.assertEqual(
                    self.anonymous.get(path, headers=headers).status_code, 401
                )
            for actor in (self.owner, self.new_actor()):
                response = actor.client.get(path)
                self.assertEqual(
                    (response.status_code, response.json()),
                    (403, {"detail": "Moderator required"}),
                )
        self.expire_session(self.moderator.token)
        for path in (URL, DETAIL.format(1)):
            self.assertEqual(self.moderator.client.get(path).status_code, 401)

    def test_empty_list_and_revoked_permission(self):
        response = self.moderator.client.get(URL)
        self.assertEqual((response.status_code, response.json()), (200, []))
        self.assertEqual(response.headers["cache-control"], "no-store")
        with self.Session() as db:
            moderators.set_moderator(db, self.moderator.email, False)
            db.commit()
        self.assertEqual(self.moderator.client.get(URL).status_code, 403)

    def test_list_filters_states_and_agrees_with_summary_and_indicator(self):
        expected = [self.item(), self.item(kind="equity", past=True)]
        self.item(funded=False)
        self.item(funded=False, past=True)
        self.item(completed=True)
        for state in (
            OpportunityStatus.DRAFT,
            OpportunityStatus.REJECTED,
            OpportunityStatus.CLOSED,
        ):
            self.item(state=state)
        response = self.moderator.client.get(URL)
        self.assertEqual(response.status_code, 200)
        self.assertEqual([row["id"] for row in response.json()], expected)
        for row, kind in zip(response.json(), ("real_estate", "equity")):
            self.assertEqual(
                set(row),
                {"id", "title", "type", "target_amount_cents", "committed_cents"},
            )
            self.assertEqual(row["type"], kind)
            self.assertEqual(
                (row["target_amount_cents"], row["committed_cents"]), (100_000, 100_000)
            )
        summary = self.moderator.client.get("/api/moderation/summary").json()
        self.assertEqual(summary["pending_acquisitions_count"], 2)
        self.assertEqual(
            {
                row["opportunity_id"]
                for row in summary["activities"]
                if row["activity_type"] == "pending_acquisition"
            },
            set(expected),
        )
        # Completar una adquisició la treu de tots dos llocs sense modificar-ne el capital.
        with self.Session() as db:
            db.execute(
                update(Opportunity)
                .where(Opportunity.id.in_(expected))
                .values(
                    acquisition_completed_at=datetime.now(UTC),
                )
            )
            db.commit()
        self.assertEqual(self.moderator.client.get(URL).json(), [])
        self.assertEqual(
            self.moderator.client.get("/api/moderation/summary").json()[
                "pending_acquisitions_count"
            ],
            0,
        )

    def test_last_completed_acquisition_clears_the_personal_indicator(self):
        oid = self.item()
        self.assertTrue(
            self.moderator.client.get("/api/auth/me").json()["has_pending_moderation"]
        )
        with self.Session() as db:
            db.get(Opportunity, oid).acquisition_completed_at = datetime.now(UTC)
            db.commit()
        self.assertFalse(
            self.moderator.client.get("/api/auth/me").json()["has_pending_moderation"]
        )

    def test_details_reuse_public_contract_for_both_types(self):
        for kind in ("real_estate", "equity"):
            oid = self.item(kind=kind)
            public = self.anonymous.get(f"/api/opportunities/{oid}").json()
            response = self.moderator.client.get(DETAIL.format(oid))
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers["cache-control"], "no-store")
            private = response.json()
            public.pop("server_time")
            private.pop("server_time")
            # La US07.1 hi afegeix la versió sobre la qual es decideix la revisió.
            self.assertEqual(private.pop("version"), 1)
            self.assertEqual(private, public)

    def test_private_details_and_images_are_only_accessible_to_moderators(self):
        for kind in ("real_estate", "equity"):
            for state in (OpportunityStatus.DRAFT, OpportunityStatus.REJECTED):
                oid = self.item(kind=kind, state=state)
                response = self.moderator.client.get(DETAIL.format(oid))
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.json()["status"], state.value)
                self.assertIsNone(response.json()["date_published"])
                self.assertEqual(
                    self.anonymous.get(f"/api/opportunities/{oid}").status_code, 404
                )
                image_url = response.json()["images"][0]["url"]
                self.assertEqual(self.anonymous.get(image_url).status_code, 404)
                outsider = self.new_actor()
                self.assertEqual(outsider.client.get(image_url).status_code, 404)
                self.assertEqual(
                    outsider.client.get(DETAIL.format(oid)).status_code, 403
                )
                image = self.moderator.client.get(image_url)
                self.assertEqual(image.status_code, 200)
                self.assertEqual(image.headers["cache-control"], "no-store")

    def test_invalid_or_missing_detail_id(self):
        self.assertEqual(
            self.moderator.client.get(DETAIL.format("invalid")).status_code, 422
        )
        self.assertEqual(
            self.moderator.client.get(DETAIL.format(99999999)).status_code, 404
        )
