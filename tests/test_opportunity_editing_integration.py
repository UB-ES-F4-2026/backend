"""Editar una oportunitat pròpia abans de rebre fons d'altres inversors (US06.2).

Tot l'estat neix de les rutes reals (registre, ingrés signat, creació amb imatges i
compromís); només la publicació i els canvis d'estat es fan per ORM.
"""
import json
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import select, text

from integration_support import (
    PNG_IMAGE,
    THREAD_TIMEOUT,
    UNAUTHORIZED,
    WEBP_IMAGE,
    Actor,
    IntegrationTestCase,
)

from app.main import app
from app.models.opportunity import Opportunity, OpportunityStatus
from app.models.opportunity_image import OpportunityImage

NOT_FOUND = {"detail": "Opportunity not found"}
NOT_MANAGEABLE = {"detail": "Opportunity can no longer be modified"}
PROMOTER_REQUIRED = {"detail": "A promoting entity is required"}
INSUFFICIENT_BALANCE = {"detail": "Insufficient available balance"}
NOTHING_TO_UPDATE = {"detail": "At least one change is required"}
EDIT_FIELDS = {
    "id",
    "type",
    "status",
    "funding_status",
    "title",
    "description",
    "location",
    "target_amount_cents",
    "committed_cents",
    "minimum_contribution_cents",
    "deadline",
    "initial_contribution_cents",
    "real_estate",
    "business",
    "images",
    "date_published",
    "can_manage",
    "investors_count",
    "acquisition_completed_at",
    "can_distribute",
    "distributed_cents",
}
JPEG_IMAGE = ("photo.jpg", b"\xff\xd8\xff\xe0image", "image/jpeg")


class EditingTestCase(IntegrationTestCase):
    database_prefix = "opportunity_editing_integration_test_"

    def setUp(self):
        super().setUp()
        self.promoter = self.new_actor(promoter=True)

    @staticmethod
    def edit(actor: Actor | None, opportunity_id, metadata, images=(), client=None):
        files = [("metadata", (None, json.dumps(metadata)))]
        files.extend(("images", image) for image in images)
        return (client or (actor.client if actor else None)).patch(
            f"/api/opportunities/{opportunity_id}",
            files=files,
            headers=actor.headers if actor else {},
        )

    def edit_ok(self, opportunity_id: int, metadata: dict, images=()) -> dict:
        response = self.edit(self.promoter, opportunity_id, metadata, images)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def editable(self, actor: Actor, opportunity_id) -> dict:
        response = actor.client.get(f"/api/me/opportunities/{opportunity_id}")
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def my_item(self, opportunity_id: int) -> dict:
        response = self.promoter.client.get("/api/me/opportunities")
        self.assertEqual(response.status_code, 200)
        (item,) = [i for i in response.json()["opportunities"] if i["id"] == opportunity_id]
        return item

    def retire(self, actor: Actor, opportunity_id: int, commitment_id: int) -> None:
        """Retira el compromís per la ruta real de la US03.2."""
        response = actor.client.post(
            f"/api/opportunities/{opportunity_id}/commitments/{commitment_id}/retire",
            headers=actor.headers,
        )
        self.assertEqual(response.status_code, 200, response.text)

    def stored(self, opportunity_id: int) -> Opportunity:
        with self.Session() as db:
            return db.get(Opportunity, opportunity_id)

    def storage_keys(self, opportunity_id: int) -> list[str]:
        with self.Session() as db:
            return list(
                db.scalars(
                    select(OpportunityImage.storage_key)
                    .where(OpportunityImage.opportunity_id == opportunity_id)
                    .order_by(OpportunityImage.position)
                )
            )

    def update_opportunity(self, opportunity_id: int, **changes) -> None:
        with self.Session() as db:
            opportunity = db.get(Opportunity, opportunity_id)
            for name, value in changes.items():
                setattr(opportunity, name, value)
            db.commit()

    def race(self, opportunity_id: int, first, second):
        """Executa dues peticions que esperen, en aquest ordre, el bloqueig de l'oportunitat."""
        with ThreadPoolExecutor(max_workers=2) as pool:
            with self.isolated.connect() as connection:
                connection.execute(
                    text("SELECT id FROM opportunities WHERE id = :id FOR UPDATE"),
                    {"id": opportunity_id},
                )
                first_future = pool.submit(first, self.new_client())
                self.wait_until_blocked(1)
                second_future = pool.submit(second, self.new_client())
                self.wait_until_blocked(2)
                connection.rollback()
            return (
                first_future.result(timeout=THREAD_TIMEOUT),
                second_future.result(timeout=THREAD_TIMEOUT),
            )

    def snapshot(self, opportunity_id: int) -> dict:
        """Tot el que una edició fallida no pot haver tocat."""
        opportunity = self.stored(opportunity_id)
        return {
            "opportunity": (
                opportunity.title,
                opportunity.status,
                opportunity.date_published,
                opportunity.target_amount_cents,
                opportunity.minimum_contribution_cents,
                opportunity.committed_cents,
                opportunity.deadline,
                opportunity.updated_at,
            ),
            "commitments": [
                (c.id, c.user_id, c.amount_cents, c.is_initial, c.retired_at)
                for c in self.commitments(opportunity_id=opportunity_id)
            ],
            "promoter_wallet": self.balances(self.promoter.id),
            "images": self.storage_keys(opportunity_id),
            "files": self.stored_files(),
        }


class EditOpportunityTest(EditingTestCase):
    def test_edits_a_pending_opportunity_and_returns_its_current_data(self):
        created = self.create_opportunity(self.promoter, images=[PNG_IMAGE])

        body = self.edit_ok(
            created["id"],
            {
                "title": "  Rehabilitació d'un mas  ",
                "location": {"municipality": "Olot", "province": "Girona", "country": "Espanya"},
                "target_amount_cents": 150_000,
                "real_estate": {"surface_m2": "300.25"},
            },
        )

        self.assertEqual(set(body), EDIT_FIELDS)
        self.assertEqual(body["title"], "Rehabilitació d'un mas")
        self.assertEqual(
            body["location"],
            {"municipality": "Olot", "province": "Girona", "country": "Espanya"},
        )
        self.assertEqual(body["target_amount_cents"], 150_000)
        # La resta de dades del tipus es conserven.
        self.assertEqual(body["real_estate"]["surface_m2"], "300.25")
        self.assertEqual(body["real_estate"]["planned_housing_units"], 4)
        self.assertEqual(
            (body["status"], body["funding_status"], body["can_manage"]),
            ("draft", "pending_review", True),
        )
        stored = self.stored(created["id"])
        self.assertEqual(
            (stored.title, stored.location, stored.target_amount_cents),
            ("Rehabilitació d'un mas", "Olot, Girona, Espanya", 150_000),
        )
        self.assertEqual(self.editable(self.promoter, created["id"]), body)

    def test_unknown_location_field_rejects_the_whole_edit(self):
        opportunity_id = self.create_opportunity(self.promoter)["id"]
        before = self.editable(self.promoter, opportunity_id)
        response = self.edit(self.promoter, opportunity_id, {
            "title": "Nou títol",
            "location": {**before["location"], "postal_code": "08001"},
        })

        self.assertEqual(response.status_code, 422, response.text)
        self.assertIn(
            ("extra_forbidden", ("location", "postal_code")),
            [(error["type"], tuple(error["loc"])) for error in response.json()["detail"]],
        )
        self.assertEqual(self.editable(self.promoter, opportunity_id), before)

    def test_editing_a_published_opportunity_keeps_it_published(self):
        opportunity_id = self.create_opportunity(self.promoter, publish=True)["id"]
        published_at = self.stored(opportunity_id).date_published
        self.assertIsNotNone(published_at)

        body = self.edit_ok(opportunity_id, {"description": "Nova descripció."})

        self.assertEqual(body["status"], "published")
        stored = self.stored(opportunity_id)
        self.assertEqual(
            (stored.status, stored.date_published), (OpportunityStatus.PUBLISHED, published_at)
        )
        self.assertIn(opportunity_id, self.catalog_ids())
        detail = self.anonymous.get(f"/api/opportunities/{opportunity_id}")
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(detail.json()["description"], "Nova descripció.")
        item = self.my_item(opportunity_id)
        self.assertEqual(
            (item["funding_status"], item["is_public"], item["can_manage"]),
            ("in_funding", True, True),
        )
        # Continua admetent aportacions.
        investor = self.new_actor(available_cents=10_000)
        self.assertEqual(self.commit(investor, opportunity_id, 5_000).status_code, 201)

    def test_an_edit_that_changes_nothing_keeps_it_published(self):
        created = self.create_opportunity(self.promoter, publish=True)
        before = self.snapshot(created["id"])

        body = self.edit_ok(created["id"], {"title": created["title"], "image_ids": [
            image["id"] for image in created["images"]
        ]})

        self.assertEqual(body["status"], "published")
        self.assertEqual(self.snapshot(created["id"]), before)

    def test_an_empty_edit_is_rejected(self):
        opportunity_id = self.create_opportunity(self.promoter)["id"]

        response = self.edit(self.promoter, opportunity_id, {})

        self.assertEqual((response.status_code, response.json()), (422, NOTHING_TO_UPDATE))

    def test_a_business_opportunity_is_edited_with_its_own_data(self):
        opportunity_id = self.create_opportunity(
            self.promoter,
            type="equity",
            real_estate=None,
            business={
                "sector": "technology",
                "phase": "growth",
                "pre_investment_valuation_cents": 900_000,
            },
        )["id"]

        body = self.edit_ok(
            opportunity_id, {"business": {"pre_investment_valuation_cents": 1_200_000}}
        )

        self.assertEqual(
            body["business"],
            {"sector": "technology", "phase": "growth", "pre_investment_valuation_cents": 1_200_000},
        )
        self.assertIsNone(body["real_estate"])


class ContributionTest(EditingTestCase):
    def test_changing_the_initial_contribution_rebalances_the_wallet(self):
        self.deposit(self.promoter.id, 20_000)
        opportunity_id = self.create_opportunity(
            self.promoter, initial_contribution_cents=10_000
        )["id"]
        self.assertEqual(self.balances(self.promoter.id), (10_000, 10_000))

        raised = self.edit_ok(opportunity_id, {"initial_contribution_cents": 15_000})

        self.assertEqual(
            (raised["initial_contribution_cents"], raised["committed_cents"]), (15_000, 15_000)
        )
        self.assertEqual(self.balances(self.promoter.id), (5_000, 15_000))
        # El mateix compromís canvia d'import: no se'n crea un altre.
        (initial,) = self.commitments(opportunity_id=opportunity_id)
        self.assertEqual((initial.amount_cents, initial.is_initial), (15_000, True))

        removed = self.edit_ok(opportunity_id, {"initial_contribution_cents": None})

        self.assertEqual(
            (removed["initial_contribution_cents"], removed["committed_cents"]), (None, 0)
        )
        self.assertEqual(self.balances(self.promoter.id), (20_000, 0))
        # No s'esborra: queda retirat, com un registre financer més.
        (retired,) = self.commitments(opportunity_id=opportunity_id)
        self.assertEqual(retired.id, initial.id)
        self.assertIsNotNone(retired.retired_at)
        self.assertEqual(
            self.promoter.client.get("/api/me/commitments").json()["commitments"], []
        )

        self.edit_ok(opportunity_id, {"initial_contribution_cents": 6_000})

        self.assertEqual(self.balances(self.promoter.id), (14_000, 6_000))
        self.assertEqual(self.stored(opportunity_id).committed_cents, 6_000)
        # Una aportació inicial nova, al costat de la retirada.
        self.assertEqual(
            [
                (c.amount_cents, c.is_initial, c.retired_at is None)
                for c in self.commitments(opportunity_id=opportunity_id)
            ],
            [(15_000, True, False), (6_000, True, True)],
        )
        self.assertEqual(
            self.editable(self.promoter, opportunity_id)["initial_contribution_cents"], 6_000
        )
        mine = self.promoter.client.get("/api/me/commitments").json()
        self.assertEqual(mine["summary"]["total_committed_cents"], 6_000)
        self.assertEqual(self.my_item(opportunity_id)["investors_count"], 1)

    def test_a_contribution_above_the_balance_is_rejected_without_changes(self):
        self.deposit(self.promoter.id, 20_000)
        opportunity_id = self.create_opportunity(
            self.promoter, initial_contribution_cents=10_000
        )["id"]
        before = self.snapshot(opportunity_id)

        response = self.edit(
            self.promoter,
            opportunity_id,
            {"title": "Nou títol", "initial_contribution_cents": 20_001},
            [JPEG_IMAGE],
        )

        self.assertEqual((response.status_code, response.json()), (409, INSUFFICIENT_BALANCE))
        self.assertEqual(self.snapshot(opportunity_id), before)

    def test_later_contributions_of_the_promoter_do_not_block_editing(self):
        self.deposit(self.promoter.id, 30_000)
        opportunity_id = self.create_opportunity(
            self.promoter, publish=True, initial_contribution_cents=10_000
        )["id"]
        self.assertEqual(self.commit(self.promoter, opportunity_id, 5_000).status_code, 201)
        self.assertTrue(self.my_item(opportunity_id)["can_manage"])
        editable = self.editable(self.promoter, opportunity_id)
        # La lectura mostra només l'aportació inicial, no la posterior.
        self.assertEqual(
            (editable["can_manage"], editable["initial_contribution_cents"]), (True, 10_000)
        )

        body = self.edit_ok(opportunity_id, {"initial_contribution_cents": 12_000})

        # Només es reajusta l'aportació inicial; la posterior es conserva.
        self.assertEqual(
            (body["initial_contribution_cents"], body["committed_cents"]), (12_000, 17_000)
        )
        self.assertEqual(self.balances(self.promoter.id), (13_000, 17_000))
        self.assertEqual(
            sorted(
                (c.amount_cents, c.is_initial, c.retired_at)
                for c in self.commitments(opportunity_id=opportunity_id)
            ),
            [(5_000, False, None), (12_000, True, None)],
        )

    def test_the_target_cannot_drop_below_the_committed_capital(self):
        # El capital compromès inclou les aportacions posteriors del promotor.
        self.deposit(self.promoter.id, 30_000)
        opportunity_id = self.create_opportunity(
            self.promoter,
            publish=True,
            initial_contribution_cents=10_000,
            target_amount_cents=100_000,
        )["id"]
        self.assertEqual(self.commit(self.promoter, opportunity_id, 5_000).status_code, 201)
        before = self.snapshot(opportunity_id)

        response = self.edit(self.promoter, opportunity_id, {"target_amount_cents": 14_000})

        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            response.json(), {"detail": "Target amount cannot be below the committed capital"}
        )
        self.assertEqual(self.snapshot(opportunity_id), before)

        # Igualar-lo sí que es permet.
        body = self.edit_ok(opportunity_id, {"target_amount_cents": 15_000})
        self.assertEqual((body["target_amount_cents"], body["committed_cents"]), (15_000, 15_000))

    def test_a_retired_later_contribution_of_the_promoter_does_not_count(self):
        self.deposit(self.promoter.id, 30_000)
        opportunity_id = self.create_opportunity(
            self.promoter, publish=True, initial_contribution_cents=10_000
        )["id"]
        later = self.commit(self.promoter, opportunity_id, 5_000).json()["commitment"]["id"]
        self.retire(self.promoter, opportunity_id, later)
        self.assertEqual(self.balances(self.promoter.id), (20_000, 10_000))
        self.assertTrue(self.my_item(opportunity_id)["can_manage"])

        body = self.edit_ok(opportunity_id, {"initial_contribution_cents": 12_000})

        # La diferència es calcula només sobre l'aportació inicial vigent: 2.000 més.
        self.assertEqual(
            (body["initial_contribution_cents"], body["committed_cents"]), (12_000, 12_000)
        )
        self.assertEqual(self.balances(self.promoter.id), (18_000, 12_000))
        self.assertEqual(self.stored(opportunity_id).committed_cents, 12_000)


class EditingRulesTest(EditingTestCase):
    def test_the_contribution_of_another_investor_blocks_editing(self):
        opportunity_id = self.create_opportunity(self.promoter, publish=True)["id"]
        investor = self.new_actor(available_cents=10_000)
        self.assertEqual(self.commit(investor, opportunity_id, 5_000).status_code, 201)
        before = self.snapshot(opportunity_id)

        response = self.edit(self.promoter, opportunity_id, {"title": "Nou títol"})

        self.assertEqual((response.status_code, response.json()), (409, NOT_MANAGEABLE))
        self.assertEqual(self.snapshot(opportunity_id), before)
        self.assertFalse(self.my_item(opportunity_id)["can_manage"])
        self.assertFalse(self.editable(self.promoter, opportunity_id)["can_manage"])

    def test_a_retired_contribution_of_another_investor_no_longer_blocks_editing(self):
        opportunity_id = self.create_opportunity(self.promoter, publish=True)["id"]
        investor = self.new_actor(available_cents=10_000)
        commitment = self.commit(investor, opportunity_id, 5_000).json()["commitment"]
        self.assertFalse(self.my_item(opportunity_id)["can_manage"])

        self.retire(investor, opportunity_id, commitment["id"])

        # L'indicador i l'edició fan servir la mateixa condició: tots dos ho permeten.
        self.assertTrue(self.my_item(opportunity_id)["can_manage"])
        self.assertTrue(self.editable(self.promoter, opportunity_id)["can_manage"])
        body = self.edit_ok(opportunity_id, {"title": "Nou títol"})
        self.assertEqual((body["title"], body["status"]), ("Nou títol", "published"))
        self.assertEqual(self.balances(investor.id), (10_000, 0))

    def test_opportunities_out_of_funding_can_no_longer_be_edited(self):
        cases = {
            "expired": {"deadline": datetime.now(UTC) - timedelta(minutes=1)},
            "closed": {"status": OpportunityStatus.CLOSED, "date_closed": datetime.now(UTC)},
            "rejected": {"status": OpportunityStatus.REJECTED, "date_published": None},
            "funded": {"committed_cents": 100_000},
        }
        for reason, changes in cases.items():
            with self.subTest(reason=reason):
                opportunity_id = self.create_opportunity(self.promoter, publish=True)["id"]
                self.update_opportunity(opportunity_id, **changes)
                before = self.snapshot(opportunity_id)

                response = self.edit(self.promoter, opportunity_id, {"title": "Nou títol"})

                self.assertEqual((response.status_code, response.json()), (409, NOT_MANAGEABLE))
                self.assertEqual(self.snapshot(opportunity_id), before)

    def test_edits_that_would_leave_it_inconsistent_fail_without_changes(self):
        self.deposit(self.promoter.id, 20_000)
        opportunity_id = self.create_opportunity(
            self.promoter, initial_contribution_cents=10_000
        )["id"]
        invalid = {
            "minimum above the target": {"minimum_contribution_cents": 100_001},
            "target below the contribution": {
                "target_amount_cents": 9_999,
                "minimum_contribution_cents": 1_000,
            },
            "minimum above the contribution": {"minimum_contribution_cents": 10_001},
            "past deadline": {"deadline": (datetime.now(UTC) - timedelta(days=1)).isoformat()},
            "naive deadline": {"deadline": "2030-01-01T00:00:00"},
            "type change": {"type": "equity"},
            "unknown field": {"rooms": 3},
            "data of the other type": {"business": {"sector": "technology"}},
            "housing units without residential use": {"real_estate": {"asset_type": "land"}},
            "blank title": {"title": "   "},
            "cleared title": {"title": None},
            "amount as text": {"target_amount_cents": "150000"},
        }
        before = self.snapshot(opportunity_id)
        for reason, metadata in invalid.items():
            with self.subTest(reason=reason):
                response = self.edit(self.promoter, opportunity_id, metadata, [JPEG_IMAGE])

                self.assertEqual(response.status_code, 422, response.text)
                self.assertEqual(self.snapshot(opportunity_id), before)

        malformed = self.edit(self.promoter, opportunity_id, None)
        self.assertEqual(malformed.status_code, 422)


class EditingAuthorizationTest(EditingTestCase):
    def setUp(self):
        super().setUp()
        self.opportunity_id = self.create_opportunity(self.promoter)["id"]
        self.before = self.snapshot(self.opportunity_id)

    def test_requires_a_session(self):
        client = self.new_client()
        response = self.edit(None, self.opportunity_id, {"title": "Nou"}, client=client)
        read = client.get(f"/api/me/opportunities/{self.opportunity_id}")

        self.assertEqual((response.status_code, response.json()), (401, UNAUTHORIZED))
        self.assertEqual((read.status_code, read.json()), (401, UNAUTHORIZED))
        self.assertEqual(self.snapshot(self.opportunity_id), self.before)

    def test_a_user_without_a_promoting_entity_cannot_edit(self):
        user = self.new_actor()

        response = self.edit(user, self.opportunity_id, {"title": "Nou"})
        read = user.client.get(f"/api/me/opportunities/{self.opportunity_id}")

        self.assertEqual((response.status_code, response.json()), (403, PROMOTER_REQUIRED))
        self.assertEqual((read.status_code, read.json()), (403, PROMOTER_REQUIRED))
        self.assertEqual(self.snapshot(self.opportunity_id), self.before)

    def test_opportunities_of_another_entity_are_not_found(self):
        other = self.new_actor(promoter=True)

        response = self.edit(other, self.opportunity_id, {"title": "Nou"})
        read = other.client.get(f"/api/me/opportunities/{self.opportunity_id}")

        self.assertEqual((response.status_code, response.json()), (404, NOT_FOUND))
        self.assertEqual((read.status_code, read.json()), (404, NOT_FOUND))
        self.assertEqual(self.snapshot(self.opportunity_id), self.before)

    def test_unknown_opportunities_are_not_found(self):
        response = self.edit(self.promoter, 999_999_999, {"title": "Nou"})

        self.assertEqual((response.status_code, response.json()), (404, NOT_FOUND))


class EditingImagesTest(EditingTestCase):
    def test_keeps_reorders_removes_and_adds_images(self):
        created = self.create_opportunity(self.promoter, images=[PNG_IMAGE, WEBP_IMAGE])
        first, second = (image["id"] for image in created["images"])
        first_key, second_key = self.storage_keys(created["id"])

        body = self.edit_ok(created["id"], {"image_ids": [second]}, [JPEG_IMAGE])

        self.assertEqual([image["id"] for image in body["images"]][0], second)
        self.assertEqual(
            [(image["position"], image["content_type"]) for image in body["images"]],
            [(0, "image/webp"), (1, "image/jpeg")],
        )
        keys = self.storage_keys(created["id"])
        self.assertEqual(keys[0], second_key)
        # El fitxer esborrat desapareix del disc; el nou hi és.
        files = {str(path).replace("\\", "/") for path in self.stored_files()}
        self.assertNotIn(first_key, files)
        self.assertEqual(set(keys), files)
        removed = self.promoter.client.get(f"/api/opportunities/{created['id']}/images/{first}")
        self.assertEqual(removed.status_code, 404)

    def test_cleanup_error_preserves_success_and_continues_with_other_files(self):
        created = self.create_opportunity(self.promoter, images=[PNG_IMAGE, WEBP_IMAGE])
        opportunity_id = created["id"]
        first, second = self.storage_keys(opportunity_id)
        unlink = Path.unlink

        def fail_first(path, *, missing_ok=False):
            if path.name == Path(first).name:
                raise PermissionError("Fitxer ocupat")
            return unlink(path, missing_ok=missing_ok)

        with patch.object(Path, "unlink", fail_first), self.assertLogs("app.core.media") as logs:
            body = self.edit_ok(opportunity_id, {"image_ids": []}, [JPEG_IMAGE])

        self.assertIn(first, logs.output[0])
        self.assertEqual(self.editable(self.promoter, opportunity_id), body)
        self.assertEqual([image["content_type"] for image in body["images"]], ["image/jpeg"])
        (replacement,) = self.storage_keys(opportunity_id)
        files = {path.as_posix() for path in self.stored_files()}
        self.assertIn(first, files)
        self.assertNotIn(second, files)
        self.assertIn(replacement, files)

    def test_reordering_alone_swaps_positions(self):
        created = self.create_opportunity(self.promoter, images=[PNG_IMAGE, WEBP_IMAGE])
        first, second = (image["id"] for image in created["images"])

        body = self.edit_ok(created["id"], {"image_ids": [second, first]})

        self.assertEqual([image["id"] for image in body["images"]], [second, first])

    def test_invalid_image_edits_fail_without_changes(self):
        created = self.create_opportunity(self.promoter, images=[PNG_IMAGE])
        (image_id,) = (image["id"] for image in created["images"])
        other_image = self.create_opportunity(self.promoter)["images"][0]["id"]
        before = self.snapshot(created["id"])
        cases = {
            "image of another opportunity": ({"image_ids": [image_id, other_image]}, []),
            "empty gallery": ({"image_ids": []}, []),
            "repeated image": ({"image_ids": [image_id, image_id]}, []),
            "unsupported file": ({"title": "Nou"}, [("doc.txt", b"plain text", "text/plain")]),
        }
        for reason, (metadata, images) in cases.items():
            with self.subTest(reason=reason):
                response = self.edit(self.promoter, created["id"], metadata, images)

                self.assertEqual(response.status_code, 422, response.text)
                self.assertEqual(self.snapshot(created["id"]), before)


class EditingAtomicityTest(EditingTestCase):
    def test_a_failure_while_committing_rolls_back_data_balance_and_files(self):
        self.deposit(self.promoter.id, 20_000)
        created = self.create_opportunity(
            self.promoter, publish=True, initial_contribution_cents=10_000, images=[PNG_IMAGE]
        )
        opportunity_id = created["id"]
        # Disparador diferit: falla al COMMIT, quan dades, saldo i imatges ja s'han escrit.
        name = f"fail_edit_{opportunity_id}"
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
        before = self.snapshot(opportunity_id)
        client = TestClient(app, base_url="https://testserver", raise_server_exceptions=False)

        response = self.edit(
            self.promoter,
            opportunity_id,
            {"title": "Nou títol", "initial_contribution_cents": 15_000, "image_ids": []},
            [JPEG_IMAGE],
            client=client,
        )

        self.assertEqual(response.status_code, 500)
        # Ni dades, ni saldo, ni imatges: el fitxer nou s'esborra i el retirat es conserva.
        self.assertEqual(self.snapshot(opportunity_id), before)


class EditingConcurrencyTest(EditingTestCase):
    def test_a_contribution_that_arrives_first_blocks_the_edit(self):
        opportunity_id = self.create_opportunity(self.promoter, publish=True)["id"]
        investor = self.new_actor(available_cents=10_000)

        contribution, edition = self.race(
            opportunity_id,
            lambda client: self.commit(investor, opportunity_id, 5_000, client),
            lambda client: self.edit(self.promoter, opportunity_id, {"title": "Nou"}, client=client),
        )

        self.assertEqual(contribution.status_code, 201)
        self.assertEqual((edition.status_code, edition.json()), (409, NOT_MANAGEABLE))
        self.assertEqual(self.stored(opportunity_id).status, OpportunityStatus.PUBLISHED)

    def test_a_contribution_after_an_edit_sees_the_edited_conditions(self):
        # L'aportació espera el bloqueig i es valida contra el mínim ja editat.
        opportunity_id = self.create_opportunity(self.promoter, publish=True)["id"]
        investor = self.new_actor(available_cents=10_000)

        edition, contribution = self.race(
            opportunity_id,
            lambda client: self.edit(
                self.promoter,
                opportunity_id,
                {"minimum_contribution_cents": 6_000},
                client=client,
            ),
            lambda client: self.commit(investor, opportunity_id, 5_000, client),
        )

        self.assertEqual(edition.status_code, 200, edition.text)
        self.assertEqual(contribution.status_code, 422)
        self.assertEqual(self.balances(investor.id), (10_000, 0))
        self.assertEqual(self.commitments(opportunity_id=opportunity_id), [])
        stored = self.stored(opportunity_id)
        self.assertEqual(
            (stored.status, stored.minimum_contribution_cents),
            (OpportunityStatus.PUBLISHED, 6_000),
        )

    def test_the_lock_wait_does_not_let_an_edit_through_after_the_deadline(self):
        opportunity_id = self.create_opportunity(self.promoter, publish=True)["id"]
        deadline = datetime.now(UTC) + timedelta(seconds=3)
        self.update_opportunity(opportunity_id, deadline=deadline)

        with ThreadPoolExecutor(max_workers=1) as pool:
            with self.isolated.connect() as connection:
                connection.execute(
                    text("SELECT id FROM opportunities WHERE id = :id FOR UPDATE"),
                    {"id": opportunity_id},
                )
                pending = pool.submit(
                    self.edit, self.promoter, opportunity_id, {"title": "Nou"}, (), self.new_client()
                )
                self.wait_until_blocked(1)
                self.assertLess(datetime.now(UTC), deadline)
                while datetime.now(UTC) <= deadline:
                    time.sleep(0.05)
                connection.rollback()
            response = pending.result(timeout=THREAD_TIMEOUT)

        self.assertEqual((response.status_code, response.json()), (409, NOT_MANAGEABLE))
        self.assertNotEqual(self.stored(opportunity_id).title, "Nou")


if __name__ == "__main__":
    unittest.main()
