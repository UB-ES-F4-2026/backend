"""Cossos de petició i resposta dels repartiments."""
from datetime import datetime
from enum import Enum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.wallet import MAX_SAFE_CENTS, BalanceRead


class DistributionCreate(BaseModel):
    # Estricte: l'import arriba en cèntims enters, no com a text ni amb decimals.
    amount_cents: int = Field(gt=0, le=MAX_SAFE_CENTS, strict=True)
    # Una per repartiment; es reutilitza només per reintentar el mateix.
    idempotency_key: UUID


class DistributionRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    opportunity_id: int
    amount_cents: int
    created_at: datetime


class DistributionResultRead(BaseModel):
    """Repartiment fet, amb el saldo de l'entitat ja actualitzat i sense dades dels inversors."""

    distribution: DistributionRead
    # Comptes amb inversions completades, inclosa l'entitat si hi ha invertit.
    investors_count: int
    # Part que ha tornat al saldo de l'entitat com a inversora; 0 si no hi ha invertit.
    promoter_share_cents: int
    wallet: BalanceRead


class DistributionConflictCode(str, Enum):
    ACQUISITION_NOT_COMPLETED = "acquisition_not_completed"
    INSUFFICIENT_BALANCE = "insufficient_balance"
    IDEMPOTENCY_KEY_REUSED = "idempotency_key_reused"


class DistributionConflictRead(BaseModel):
    detail: str
    # Distingeix els conflictes sense dependre del text de `detail`.
    code: DistributionConflictCode
