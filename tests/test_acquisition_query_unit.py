"""Proves pures del contracte de la llista d'adquisicions."""

import unittest
from types import SimpleNamespace

from pydantic import ValidationError

from app.schemas.acquisition import AcquisitionRead


class AcquisitionReadTest(unittest.TestCase):
    def test_exact_contract_for_both_opportunity_types(self):
        for kind in ("real_estate", "equity"):
            with self.subTest(kind=kind):
                values = dict(
                    id=15,
                    title="Adquisició finançada",
                    type=kind,
                    target_amount_cents=30_000_000,
                    committed_cents=30_000_000,
                )
                self.assertEqual(
                    AcquisitionRead.model_validate(
                        SimpleNamespace(**values, user_id=4, description="privada")
                    ).model_dump(mode="json"),
                    values,
                )

    def test_unknown_type_is_rejected(self):
        with self.assertRaises(ValidationError):
            AcquisitionRead(
                id=1,
                title="Prova",
                type="unknown",
                target_amount_cents=100,
                committed_cents=100,
            )
