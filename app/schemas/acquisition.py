"""Contracte de lectura de la llista d'adquisicions de la US07.2."""

from pydantic import BaseModel, ConfigDict

from app.models.opportunity import OpportunityType


class AcquisitionRead(BaseModel):
    """Imports en cèntims i noms coherents amb el contracte d'oportunitats."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    title: str
    type: OpportunityType
    target_amount_cents: int
    committed_cents: int
