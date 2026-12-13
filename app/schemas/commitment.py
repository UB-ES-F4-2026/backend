"""Cossos de petició i resposta dels compromisos."""
from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field

from app.core.funding import FundingStatus
from app.models.opportunity import OpportunityType
from app.schemas.wallet import MAX_SAFE_CENTS, BalanceRead


class CommitmentCreate(BaseModel):
    # Estricte: l'import arriba en cèntims enters, no com a text ni amb decimals.
    amount_cents: int = Field(gt=0, le=MAX_SAFE_CENTS, strict=True)


class CommitmentRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    opportunity_id: int
    amount_cents: int
    created_at: datetime
    # Percentatge de l'empresa; només en oportunitats empresarials.
    estimated_equity: Decimal | None = None


class OpportunityFundingRead(BaseModel):
    """Capital de l'oportunitat després del compromís, per actualitzar-ne el progrés."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    target_amount_cents: int
    committed_cents: int


class CommitmentResultRead(BaseModel):
    """Compromís creat, amb el capital de l'oportunitat i el saldo ja actualitzats."""

    commitment: CommitmentRead
    opportunity: OpportunityFundingRead
    wallet: BalanceRead


class RetiredCommitmentRead(CommitmentRead):
    retired_at: datetime


class RetireCommitmentResultRead(BaseModel):
    """Compromís retirat, amb el capital de l'oportunitat i el saldo ja actualitzats."""

    commitment: RetiredCommitmentRead
    opportunity: OpportunityFundingRead
    wallet: BalanceRead


class CommitmentOpportunityRead(BaseModel):
    """Estat actual de l'oportunitat d'un compromís, tal com es mostra a «Mis inversiones»."""

    id: int
    title: str
    type: OpportunityType
    # Estat en el moment de la consulta, no el que tenia en comprometre l'import.
    funding_status: FundingStatus
    target_amount_cents: int
    committed_cents: int
    deadline: datetime
    # Només les oportunitats públiques tenen detall: una aportació inicial a una
    # oportunitat pròpia pendent de revisió es llista, però no s'hi pot enllaçar.
    is_public: bool


class UserCommitmentRead(BaseModel):
    """Un compromís reservat de l'usuari autenticat amb la seva oportunitat."""

    id: int
    amount_cents: int
    created_at: datetime
    # Percentatge de l'empresa; només en oportunitats empresarials.
    estimated_equity: Decimal | None
    # Si es pot retirar: oportunitat en finançament i aportació no inicial.
    can_retire: bool
    opportunity: CommitmentOpportunityRead


class ContributionRead(BaseModel):
    """Una de les aportacions que formen una inversió completada."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    amount_cents: int
    created_at: datetime


class ReceivedDistributionRead(BaseModel):
    """Un repartiment rebut, amb la part de l'usuari autenticat i mai el total repartit."""

    model_config = ConfigDict(from_attributes=True)

    # Identificador del repartiment.
    id: int
    amount_cents: int
    # Data i hora del repartiment.
    created_at: datetime


class UserInvestmentRead(BaseModel):
    """Inversió de l'usuari en una oportunitat amb l'adquisició completada (US08.3).

    N'hi ha una per oportunitat, encara que l'usuari hi hagi aportat diverses vegades.
    """

    opportunity: CommitmentOpportunityRead
    completed_at: datetime
    # Percentatge de l'empresa pel total invertit; només en oportunitats empresarials.
    estimated_equity: Decimal | None
    invested_cents: int
    # Suma de `distributions`; 0 si encara no n'ha rebut cap.
    received_cents: int
    # Les dues llistes van del més recent al més antic.
    contributions: list[ContributionRead]
    distributions: list[ReceivedDistributionRead]


class UserCommitmentsSummaryRead(BaseModel):
    # Suma dels compromisos reservats: coincideix amb el saldo compromès.
    total_committed_cents: int
    commitments_count: int
    # Compromisos, no oportunitats: dos en la mateixa oportunitat compten dos.
    in_funding_count: int
    # Totals de les inversions completades.
    total_invested_cents: int
    total_received_cents: int


class UserCommitmentsRead(BaseModel):
    """«Mis inversiones»: compromisos reservats i inversions completades, per separat."""

    summary: UserCommitmentsSummaryRead
    # Un per aportació, del més recent al més antic.
    commitments: list[UserCommitmentRead]
    # Una per oportunitat, de l'adquisició completada més recent a la més antiga.
    investments: list[UserInvestmentRead]
