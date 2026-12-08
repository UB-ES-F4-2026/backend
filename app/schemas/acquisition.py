"""Contracte de lectura de la llista d'adquisicions de la US07.2."""

from datetime import datetime

from pydantic import BaseModel, ConfigDict, StrictBool, field_validator

from app.models.opportunity import OpportunityType


class AcquisitionRead(BaseModel):
    """Imports en cèntims i noms coherents amb el contracte d'oportunitats."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    title: str
    type: OpportunityType
    target_amount_cents: int
    committed_cents: int


class AcquisitionComplete(BaseModel):
    """Confirmació explícita: el moderador ha verificat l'operació externa."""

    model_config = ConfigDict(extra="forbid")
    external_operation_confirmed: StrictBool

    @field_validator("external_operation_confirmed")
    @classmethod
    def require_confirmation(cls, value: bool) -> bool:
        if not value:
            raise ValueError("External operation must be confirmed")
        return value


class CompletedAcquisitionRead(AcquisitionRead):
    acquisition_completed_at: datetime
    completed_commitments_count: int
