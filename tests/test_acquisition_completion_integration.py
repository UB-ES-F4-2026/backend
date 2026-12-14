"""Compleció real amb wallets, compromisos, permisos i bloquejos PostgreSQL."""

from datetime import UTC, datetime, timedelta
from sqlalchemy import event, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from fastapi.testclient import TestClient
from app import moderators
from app.main import app
from app.models.commitment import Commitment
from app.models.opportunity import Opportunity, OpportunityStatus
from app.models.wallet import Wallet
from tests.integration_support import IntegrationTestCase, payment_event

BODY = {"external_operation_confirmed": True}


def url(oid):
    return f"/api/moderation/acquisitions/{oid}/complete"


class AcquisitionCompletionTest(IntegrationTestCase):
    def setUp(self):
        super().setUp()
        with self.Session() as db:
            db.execute(
                update(Opportunity).values(
                    status=OpportunityStatus.REJECTED, date_closed=None
                )
            )
            db.commit()
        self.owner = self.new_actor(promoter=True, available_cents=300_000)
        self.first = self.new_actor(available_cents=300_000)
        self.second = self.new_actor(available_cents=300_000)
        self.moderator = self.new_actor()
        with self.Session() as db:
            moderators.set_moderator(db, self.moderator.email, True)
            db.commit()

    def funded(self, kind="real_estate", retired=False):
        changes = dict(initial_contribution_cents=20_000)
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
        oid = self.create_opportunity(self.owner, publish=True, **changes)["id"]
        if retired:
            response = self.commit(self.first, oid, 5_000)
            cid = response.json()["commitment"]["id"]
            self.assertEqual(
                self.first.client.post(
                    f"/api/opportunities/{oid}/commitments/{cid}/retire"
                ).status_code,
                200,
            )
        for actor, amount in (
            (self.first, 30_000),
            (self.first, 20_000),
            (self.second, 30_000),
        ):
            self.assertEqual(self.commit(actor, oid, amount).status_code, 201)
        return oid

    def snapshot(self, oid):
        with self.Session() as db:
            return (
                db.get(Opportunity, oid).acquisition_completed_at,
                [
                    (c.id, c.completed_at, c.retired_at)
                    for c in db.scalars(
                        select(Commitment)
                        .where(Commitment.opportunity_id == oid)
                        .order_by(Commitment.id)
                    )
                ],
                [self.balances(a.id) for a in (self.owner, self.first, self.second)],
                db.get(Opportunity, oid).committed_cents,
            )

    def complete(self, oid):
        return self.moderator.client.post(url(oid), json=BODY)

    def test_both_types_consume_only_their_reserves_and_keep_investment_history(self):
        other = self.create_opportunity(self.owner, publish=True)["id"]
        self.assertEqual(self.commit(self.first, other, 10_000).status_code, 201)
        for kind in ("real_estate", "equity"):
            oid = self.funded(kind, retired=True)
            before = {
                a.id: self.balances(a.id) for a in (self.owner, self.first, self.second)
            }
            result = self.complete(oid)
            self.assertEqual(result.status_code, 200, result.text)
            self.assertEqual(result.headers["cache-control"], "no-store")
            self.assertEqual(
                set(result.json()),
                {
                    "id",
                    "title",
                    "type",
                    "target_amount_cents",
                    "committed_cents",
                    "acquisition_completed_at",
                    "completed_commitments_count",
                },
            )
            self.assertEqual(result.json()["completed_commitments_count"], 4)
            self.assertEqual(result.json()["committed_cents"], 100_000)
            for actor, amount in (
                (self.owner, 20_000),
                (self.first, 50_000),
                (self.second, 30_000),
            ):
                self.assertEqual(
                    self.balances(actor.id),
                    (before[actor.id][0], before[actor.id][1] - amount),
                )
                data = actor.client.get("/api/me/commitments").json()
                self.assertNotIn(oid, [c["opportunity"]["id"] for c in data["commitments"]])
                (investment,) = [
                    i for i in data["investments"] if i["opportunity"]["id"] == oid
                ]
                self.assertTrue(investment["completed_at"])
                self.assertEqual(investment["invested_cents"], amount)
                self.assertEqual(
                    data["summary"]["total_committed_cents"], self.balances(actor.id)[1]
                )
            stored = self.commitments(opportunity_id=oid)
            self.assertTrue(
                all(c.completed_at is None for c in stored if c.retired_at is not None)
            )
            timestamps = {c.completed_at for c in stored if c.retired_at is None}
            self.assertEqual(len(timestamps), 1)
            self.assertEqual(self.snapshot(oid)[0], next(iter(timestamps)))
            ids = {
                r["id"]
                for r in self.moderator.client.get(
                    "/api/moderation/acquisitions"
                ).json()
            }
            self.assertNotIn(oid, ids)
            self.assertEqual(
                self.moderator.client.get("/api/moderation/summary").json()[
                    "pending_acquisitions_count"
                ],
                0,
            )

    def test_completed_twice_does_not_consume_twice(self):
        oid = self.funded()
        self.assertEqual(self.complete(oid).status_code, 200)
        before = self.snapshot(oid)
        response = self.complete(oid)
        self.assertEqual(
            (response.status_code, response.json()),
            (409, {"detail": "Acquisition already completed"}),
        )
        self.assertEqual(self.snapshot(oid), before)
        self.assertFalse(
            self.moderator.client.get("/api/auth/me").json()["has_pending_moderation"]
        )

    def test_role_session_and_confirmation_validation(self):
        oid = self.funded()
        before = self.snapshot(oid)
        self.assertEqual(self.anonymous.post(url(oid), json=BODY).status_code, 401)
        self.assertEqual(
            self.anonymous.post(
                url(oid), json=BODY, headers={"Cookie": "session=invalid"}
            ).status_code,
            401,
        )
        for actor in (self.owner, self.first):
            self.assertEqual(actor.client.post(url(oid), json=BODY).status_code, 403)
        for body in (
            {},
            {"external_operation_confirmed": False},
            {"external_operation_confirmed": 1},
        ):
            self.assertEqual(
                self.moderator.client.post(url(oid), json=body).status_code, 422
            )
        self.assertEqual(
            self.moderator.client.post(url("invalid"), json=BODY).status_code, 422
        )
        self.assertEqual(self.complete(99999999).status_code, 404)
        self.expire_session(self.moderator.token)
        self.assertEqual(self.complete(oid).status_code, 401)
        self.assertEqual(self.snapshot(oid), before)

    def test_unfunded_closed_rejected_and_draft_have_no_effects(self):
        for state in OpportunityStatus:
            oid = self.create_opportunity(self.owner, publish=True)["id"]
            with self.Session() as db:
                o = db.get(Opportunity, oid)
                o.status = state
                o.date_closed = (
                    datetime.now(UTC) if state == OpportunityStatus.CLOSED else None
                )
                if state != OpportunityStatus.PUBLISHED:
                    o.committed_cents = o.target_amount_cents
                o.deadline = datetime.now(UTC) - timedelta(days=1)
                db.commit()
            before = self.snapshot(oid)
            self.assertEqual(self.complete(oid).status_code, 409)
            self.assertEqual(self.snapshot(oid), before)

    def test_funded_after_deadline_can_be_completed(self):
        oid = self.funded()
        with self.Session() as db:
            db.get(Opportunity, oid).deadline = datetime.now(UTC) - timedelta(days=1)
            db.commit()
        self.assertEqual(self.complete(oid).status_code, 200)

    def test_corrupt_totals_missing_or_insufficient_wallet_do_not_change_anything(self):
        for corruption in ("total", "balance", "missing", "partial"):
            oid = self.funded()
            with self.Session() as db:
                if corruption == "total":
                    db.get(Opportunity, oid).committed_cents += 1
                elif corruption == "partial":
                    db.scalar(
                        select(Commitment).where(Commitment.opportunity_id == oid)
                    ).completed_at = datetime.now(UTC)
                else:
                    wallet = db.scalar(
                        select(Wallet).where(Wallet.user_id == self.second.id)
                    )
                    if corruption == "missing":
                        db.delete(wallet)
                    else:
                        wallet.committed_cents = 0
                db.commit()
            before = self.snapshot(oid)
            self.assertEqual(self.complete(oid).status_code, 409)
            self.assertEqual(self.snapshot(oid), before)
            # Restaura el wallet per poder preparar el cas següent amb la mateixa persona.
            if corruption in ("balance", "missing"):
                with self.Session() as db:
                    wallet = db.scalar(
                        select(Wallet).where(Wallet.user_id == self.second.id)
                    )
                    if wallet is None:
                        db.add(
                            Wallet(
                                user_id=self.second.id,
                                available_cents=300_000,
                                committed_cents=30_000,
                            )
                        )
                    else:
                        wallet.committed_cents = 30_000
                    db.commit()

    def test_commit_failure_rolls_back_every_stamp_and_every_wallet(self):
        oid = self.funded()
        before = self.snapshot(oid)

        def fail(session):
            if any(
                isinstance(o, Opportunity) and o.acquisition_completed_at is not None
                for o in session.identity_map.values()
            ):
                raise IntegrityError("injected commit failure", {}, Exception())

        event.listen(Session, "before_commit", fail)
        try:
            self.assertEqual(self.complete(oid).status_code, 409)
        finally:
            event.remove(Session, "before_commit", fail)
        self.assertEqual(self.snapshot(oid), before)
        self.assertEqual(self.complete(oid).status_code, 200)

    def test_two_completions_of_same_acquisition_consume_once(self):
        oid = self.funded()
        responses = self.simultaneous(
            [
                lambda client: client.post(
                    url(oid), json=BODY, headers=self.moderator.headers
                ),
                lambda client: client.post(
                    url(oid), json=BODY, headers=self.moderator.headers
                ),
            ],
            queued_behind_wallet_of=self.owner.id,
        )
        self.assertEqual(sorted(r.status_code for r in responses), [200, 409])
        self.assertEqual(
            [self.balances(a.id)[1] for a in (self.owner, self.first, self.second)],
            [0, 0, 0],
        )

    def test_different_acquisitions_with_shared_investors_complete_without_deadlock(
        self,
    ):
        a, b = self.funded(), self.funded("equity")
        responses = self.simultaneous(
            [
                lambda client: client.post(
                    url(a), json=BODY, headers=self.moderator.headers
                ),
                lambda client: client.post(
                    url(b), json=BODY, headers=self.moderator.headers
                ),
            ],
            queued_behind_wallet_of=self.owner.id,
        )
        self.assertEqual([r.status_code for r in responses], [200, 200])
        self.assertEqual(
            [self.balances(a.id)[1] for a in (self.owner, self.first, self.second)],
            [0, 0, 0],
        )

    def test_deposit_racing_completion_is_preserved(self):
        oid = self.funded()
        before = self.balances(self.first.id)
        responses = self.simultaneous(
            [
                lambda client: client.post(
                    url(oid), json=BODY, headers=self.moderator.headers
                ),
                lambda client: self.post_event(
                    payment_event(self.first.id, 1000), client=client
                ),
            ],
            queued_behind_wallet_of=self.first.id,
        )
        self.assertEqual([r.status_code for r in responses], [200, 200])
        self.assertEqual(self.balances(self.first.id), (before[0] + 1000, 0))

    def test_unexpected_error_rolls_back_before_returning_500(self):
        oid = self.funded()
        before = self.snapshot(oid)

        def fail(session):
            if any(
                isinstance(o, Opportunity) and o.acquisition_completed_at is not None
                for o in session.identity_map.values()
            ):
                raise RuntimeError("injected unexpected failure")

        event.listen(Session, "before_commit", fail)
        try:
            with TestClient(
                app, base_url="https://testserver", raise_server_exceptions=False
            ) as client:
                response = client.post(
                    url(oid), json=BODY, headers=self.moderator.headers
                )
            self.assertEqual(response.status_code, 500)
            self.assertNotIn("injected", response.text)
        finally:
            event.remove(Session, "before_commit", fail)
        self.assertEqual(self.snapshot(oid), before)
