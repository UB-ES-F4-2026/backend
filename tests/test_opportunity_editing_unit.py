"""Regles pures de l'edició d'una oportunitat (US06.2)."""
import unittest
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from pydantic import ValidationError

from app.core.opportunity_editing import (
    NoImagesLeft,
    OpportunityNotManageable,
    TargetBelowCommitted,
    UnknownImages,
    current_state,
    ensure_manageable,
    ensure_target_covers_commitments,
    has_changes,
    is_manageable,
    merge_update,
    plan_images,
    split_location,
)
from app.model_registry import load_models
from app.models.business_opportunity import BusinessOpportunity, BusinessPhase, BusinessSector
from app.models.opportunity import Opportunity, OpportunityStatus, OpportunityType
from app.models.opportunity_image import OpportunityImage
from app.models.real_estate_opportunity import (
    AssetType,
    IntendedUse,
    RealEstateOpportunity,
    RealEstatePurpose,
)
from app.schemas.opportunity import OpportunityCreate, OpportunityUpdate

# Instanciar els models configura els mappers, que necessiten tots els models carregats.
load_models()

NOW = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)
FUTURE = datetime.now(UTC) + timedelta(days=60)


def opportunity(**changes) -> Opportunity:
    """Una oportunitat immobiliària publicada i en finançament, sense desar-la."""
    values = {
        "id": 1,
        "user_id": 10,
        "type": OpportunityType.REAL_ESTATE,
        "status": OpportunityStatus.PUBLISHED,
        "title": "Piso en Girona",
        "description": "Descripció.",
        "location": "Girona, Girona, Espanya",
        "target_amount_cents": 100_000,
        "committed_cents": 10_000,
        "minimum_contribution_cents": 5_000,
        "deadline": FUTURE,
        "date_published": NOW - timedelta(days=1),
        "date_closed": None,
    }
    values.update(changes)
    result = Opportunity(**values)
    if result.type == OpportunityType.REAL_ESTATE:
        result.real_estate = RealEstateOpportunity(
            purpose=RealEstatePurpose.ACQUISITION_AND_RENOVATION,
            intended_use=IntendedUse.RENTAL,
            asset_type=AssetType.RESIDENTIAL,
            surface_m2=Decimal("250.50"),
            planned_housing_units=4,
            estimated_works_end=date(2027, 6, 30),
            estimated_rental_start=None,
            public_latitude=None,
            public_longitude=None,
        )
    else:
        result.business = BusinessOpportunity(
            sector=BusinessSector.TECHNOLOGY,
            phase=BusinessPhase.GROWTH,
            pre_investment_valuation_cents=900_000,
        )
    return result


def edited(update: dict, *, contribution: int = 10_000, **changes) -> OpportunityCreate:
    """Valida l'estat resultant d'aplicar el parche, com fa l'edició."""
    state = current_state(opportunity(**changes), contribution)
    return OpportunityCreate.model_validate(
        merge_update(state, OpportunityUpdate.model_validate(update))
    )


def image(image_id: int, position: int) -> OpportunityImage:
    return OpportunityImage(id=image_id, position=position, storage_key=f"k{image_id}")


class ManageableTest(unittest.TestCase):
    def test_in_funding_and_pending_review_without_other_investors(self):
        for status in (OpportunityStatus.PUBLISHED, OpportunityStatus.DRAFT):
            with self.subTest(status=status):
                self.assertTrue(
                    is_manageable(
                        opportunity(status=status), has_external_commitments=False, now=NOW
                    )
                )

    def test_a_pending_review_opportunity_past_its_deadline_is_still_manageable(self):
        # Pendent de revisió preval sobre el termini: es pot editar per allargar-lo.
        draft = opportunity(status=OpportunityStatus.DRAFT, deadline=NOW - timedelta(days=1))
        self.assertTrue(is_manageable(draft, has_external_commitments=False, now=NOW))

    def test_the_contribution_of_another_investor_blocks_it(self):
        self.assertFalse(is_manageable(opportunity(), has_external_commitments=True, now=NOW))
        with self.assertRaises(OpportunityNotManageable):
            ensure_manageable(opportunity(), has_external_commitments=True, now=NOW)

    def test_out_of_funding_it_is_no_longer_manageable(self):
        cases = {
            "funded": {"committed_cents": 100_000},
            "expired": {"deadline": NOW},
            "closed": {"status": OpportunityStatus.CLOSED, "date_closed": NOW},
            "rejected": {"status": OpportunityStatus.REJECTED},
            # Una segona cancel·lació la troba ja cancel·lada.
            "cancelled": {"status": OpportunityStatus.CANCELLED},
        }
        for reason, changes in cases.items():
            with self.subTest(reason=reason):
                with self.assertRaises(OpportunityNotManageable):
                    ensure_manageable(
                        opportunity(**changes), has_external_commitments=False, now=NOW
                    )


class LocationTest(unittest.TestCase):
    def test_splits_the_three_components(self):
        self.assertEqual(
            split_location("Sant Cugat del Vallès, Barcelona, Espanya"),
            {"municipality": "Sant Cugat del Vallès", "province": "Barcelona", "country": "Espanya"},
        )

    def test_a_comma_inside_the_municipality_is_kept(self):
        self.assertEqual(
            split_location("Palma, Illa, Illes Balears, Espanya")["municipality"], "Palma, Illa"
        )

    def test_a_location_without_components_stays_in_the_municipality(self):
        self.assertEqual(
            split_location("Barcelona"),
            {"municipality": "Barcelona", "province": "", "country": ""},
        )


class UpdateShapeTest(unittest.TestCase):
    def test_unknown_fields_and_the_type_are_rejected(self):
        for body in ({"type": "equity"}, {"titel": "x"}, {"real_estate": {"rooms": 3}}):
            with self.subTest(body=body):
                with self.assertRaises(ValidationError):
                    OpportunityUpdate.model_validate(body)

    def test_amounts_must_be_positive_integers(self):
        for value in (0, -1, 10.5, "100"):
            with self.subTest(value=value):
                with self.assertRaises(ValidationError):
                    OpportunityUpdate.model_validate({"target_amount_cents": value})

    def test_repeated_images_are_rejected(self):
        with self.assertRaises(ValidationError):
            OpportunityUpdate.model_validate({"image_ids": [1, 2, 1]})


class MergedStateTest(unittest.TestCase):
    def test_absent_fields_keep_their_current_value(self):
        result = edited({"title": "  Nou títol  "})

        self.assertEqual(result.title, "Nou títol")
        self.assertEqual(result.target_amount_cents, 100_000)
        self.assertEqual(result.initial_contribution_cents, 10_000)
        self.assertEqual(result.real_estate.surface_m2, Decimal("250.50"))

    def test_type_data_is_merged_field_by_field(self):
        result = edited({"real_estate": {"surface_m2": "300.00"}})

        self.assertEqual(result.real_estate.surface_m2, Decimal("300.00"))
        self.assertEqual(result.real_estate.planned_housing_units, 4)

    def test_a_minimum_above_the_target_is_rejected(self):
        with self.assertRaisesRegex(ValidationError, "Minimum contribution cannot exceed"):
            edited({"minimum_contribution_cents": 100_001})

    def test_a_target_below_the_current_minimum_is_rejected(self):
        with self.assertRaisesRegex(ValidationError, "Minimum contribution cannot exceed"):
            edited({"target_amount_cents": 4_999}, contribution=0)

    def test_a_target_below_the_contribution_already_made_is_rejected(self):
        # El parche no toca l'aportació, però l'estat resultant la deixaria fora de rang.
        with self.assertRaisesRegex(ValidationError, "within the funding range"):
            edited({"target_amount_cents": 9_999, "minimum_contribution_cents": 1_000})

    def test_a_minimum_above_the_contribution_already_made_is_rejected(self):
        with self.assertRaisesRegex(ValidationError, "within the funding range"):
            edited({"minimum_contribution_cents": 10_001})

    def test_removing_the_contribution_lifts_its_range(self):
        result = edited({"initial_contribution_cents": None, "minimum_contribution_cents": 20_000})
        self.assertIsNone(result.initial_contribution_cents)

    def test_a_past_deadline_is_rejected_even_if_it_was_not_edited(self):
        with self.assertRaisesRegex(ValidationError, "Deadline must be in the future"):
            edited(
                {"title": "Nou"},
                status=OpportunityStatus.DRAFT,
                deadline=datetime.now(UTC) - timedelta(days=1),
            )

    def test_conditional_type_fields_are_checked_on_the_result(self):
        # Deixa de ser residencial però conserva els habitatges previstos.
        with self.assertRaisesRegex(ValidationError, "Planned housing units"):
            edited({"real_estate": {"asset_type": "commercial"}})
        result = edited({"real_estate": {"asset_type": "commercial", "planned_housing_units": None}})
        self.assertIsNone(result.real_estate.planned_housing_units)

    def test_data_of_the_other_type_or_none_is_rejected(self):
        # Dades d'un tipus que l'oportunitat no té: incompletes i, a més, del tipus equivocat.
        with self.assertRaises(ValidationError):
            edited({"business": {"sector": "technology"}})
        with self.assertRaises(ValidationError):
            edited({"real_estate": {"surface_m2": "10"}}, type=OpportunityType.EQUITY)
        with self.assertRaisesRegex(ValidationError, "Real estate data is required"):
            edited({"real_estate": None})
        with self.assertRaisesRegex(ValidationError, "Business data is required"):
            edited({"business": None}, type=OpportunityType.EQUITY)

    def test_required_fields_cannot_be_cleared(self):
        for field in ("title", "description", "target_amount_cents", "deadline", "location"):
            with self.subTest(field=field):
                with self.assertRaises(ValidationError):
                    edited({field: None})

    def test_detects_whether_anything_changes(self):
        state = current_state(opportunity(), 10_000)
        same = merge_update(state, OpportunityUpdate.model_validate({"title": "Piso en Girona"}))
        other = merge_update(state, OpportunityUpdate.model_validate({"title": "Pis a Girona"}))

        self.assertFalse(has_changes(state, OpportunityCreate.model_validate(same)))
        self.assertTrue(has_changes(state, OpportunityCreate.model_validate(other)))


class CommittedCapitalTest(unittest.TestCase):
    """L'objectiu ha de cobrir l'aportació inicial resultant i la resta de compromisos."""

    def test_the_target_may_equal_the_committed_capital(self):
        # 10.000 d'aportació inicial + 5.000 d'altres aportacions del promotor.
        ensure_target_covers_commitments(
            edited({"target_amount_cents": 15_000, "minimum_contribution_cents": 1_000}), 5_000
        )

    def test_a_target_below_the_committed_capital_is_rejected(self):
        result = edited({"target_amount_cents": 14_999, "minimum_contribution_cents": 1_000})
        with self.assertRaises(TargetBelowCommitted) as raised:
            ensure_target_covers_commitments(result, 5_000)
        self.assertEqual(
            (raised.exception.target_cents, raised.exception.committed_cents), (14_999, 15_000)
        )

    def test_the_resulting_initial_contribution_is_the_one_counted(self):
        result = edited(
            {"initial_contribution_cents": 20_000, "target_amount_cents": 24_999},
        )
        with self.assertRaises(TargetBelowCommitted):
            ensure_target_covers_commitments(result, 5_000)
        ensure_target_covers_commitments(
            edited({"initial_contribution_cents": None, "target_amount_cents": 5_000}), 5_000
        )

class ImagePlanTest(unittest.TestCase):
    def setUp(self):
        self.images = [image(5, 1), image(4, 0), image(6, 2)]

    def test_without_ids_every_image_is_kept_in_order(self):
        plan = plan_images(self.images, None, 0)

        self.assertEqual([i.id for i in plan.kept], [4, 5, 6])
        self.assertEqual(plan.removed, [])
        self.assertFalse(plan.changes)

    def test_reorders_and_removes(self):
        plan = plan_images(self.images, [6, 4], 1)

        self.assertEqual([i.id for i in plan.kept], [6, 4])
        self.assertEqual([i.id for i in plan.removed], [5])
        self.assertTrue(plan.changes)

    def test_a_new_order_alone_is_a_change(self):
        self.assertTrue(plan_images(self.images, [5, 4, 6], 0).changes)

    def test_images_of_another_opportunity_are_rejected(self):
        with self.assertRaises(UnknownImages) as raised:
            plan_images(self.images, [4, 99], 0)
        self.assertEqual(raised.exception.image_ids, [99])

    def test_the_gallery_cannot_end_up_empty(self):
        with self.assertRaises(NoImagesLeft):
            plan_images(self.images, [], 0)
        self.assertEqual(plan_images(self.images, [], 1).removed, sorted(
            self.images, key=lambda i: i.position
        ))


if __name__ == "__main__":
    unittest.main()
