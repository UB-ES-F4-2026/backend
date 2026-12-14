"""Consulta SQL d'adquisicions candidates sobre PostgreSQL real, sense endpoint."""

from datetime import UTC, datetime, timedelta

from integration_support import IntegrationTestCase
from app.api.queries.acquisitions import funded_acquisitions_statement
from app.models.business_opportunity import BusinessSector, BusinessPhase
from app.models.opportunity import Opportunity, OpportunityStatus
from app.schemas.acquisition import AcquisitionRead


class AcquisitionQueryTest(IntegrationTestCase):
    def candidate(
        self,
        owner,
        *,
        kind="real_estate",
        state=OpportunityStatus.PUBLISHED,
        committed=100_000,
        past=False,
        completed=False,
    ):
        changes = {}
        if kind == "equity":
            changes.update(
                type="equity",
                real_estate=None,
                business={
                    "sector": next(iter(BusinessSector)).value,
                    "phase": next(iter(BusinessPhase)).value,
                    "pre_investment_valuation_cents": 900_000,
                },
            )
        item = self.create_opportunity(owner, publish=True, **changes)
        with self.Session() as db:
            stored = db.get(Opportunity, item["id"])
            stored.acquisition_completed_at = datetime.now(UTC) if completed else None
            stored.committed_cents = committed
            stored.status = state
            stored.date_closed = (
                datetime.now(UTC) if state == OpportunityStatus.CLOSED else None
            )
            stored.deadline = datetime.now(UTC) + timedelta(days=-1 if past else 1)
            db.commit()
        return item["id"]

    def rows(self, ids):
        with self.Session() as db:
            # Cada prova limita les assercions a les seves pròpies dades.
            statement = funded_acquisitions_statement().where(Opportunity.id.in_(ids))
            return [
                AcquisitionRead.model_validate(row).model_dump(mode="json")
                for row in db.execute(statement)
            ]

    def test_includes_both_types_at_target_or_above_even_after_deadline(self):
        owner = self.new_actor(promoter=True)
        ids = [
            self.candidate(owner),
            self.candidate(owner, kind="equity", committed=100_001, past=True),
        ]
        result = self.rows(ids)
        self.assertEqual([x["id"] for x in result], ids)
        self.assertEqual([x["type"] for x in result], ["real_estate", "equity"])
        self.assertEqual([x["committed_cents"] for x in result], [100_000, 100_001])
        self.assertTrue(all(x["target_amount_cents"] == 100_000 for x in result))

    def test_excludes_unfunded_expired_draft_rejected_and_closed(self):
        owner = self.new_actor(promoter=True)
        ids = [
            self.candidate(owner, committed=99_999),
            self.candidate(owner, committed=99_999, past=True),
            self.candidate(owner, completed=True),
        ]
        ids.extend(
            self.candidate(owner, state=state)
            for state in (
                OpportunityStatus.DRAFT,
                OpportunityStatus.REJECTED,
                OpportunityStatus.CLOSED,
            )
        )
        self.assertEqual(self.rows(ids), [])

    def test_empty_selection_returns_empty_list(self):
        self.assertEqual(self.rows([]), [])
