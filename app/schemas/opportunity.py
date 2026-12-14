"""Request and response bodies for investment opportunities."""
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StrictInt, computed_field, field_validator, model_validator

from app.core.funding import FundingStatus, funding_status
from app.models.opportunity import OpportunityStatus, OpportunityType
from app.models.business_opportunity import BusinessPhase, BusinessSector
from app.models.real_estate_opportunity import AssetType, IntendedUse, RealEstatePurpose
from app.schemas.promoting_entity import PromotingEntityRead
from app.schemas.text import StorableText
from app.schemas.wallet import MAX_SAFE_CENTS

# Import en cèntims: enter positiu que JavaScript pot representar sense pèrdua.
AmountCents = Annotated[StrictInt, Field(gt=0, le=MAX_SAFE_CENTS)]


class OpportunityImageRead(BaseModel):
    """Referència pública a una imatge ordenada d'una oportunitat."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    content_type: str
    position: int
    url: str


class OpportunityRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    user_id: int | None
    status: OpportunityStatus
    type: OpportunityType
    title: str
    description: str
    location: str
    cover_image_url: str | None
    saved: bool = False
    images: list[OpportunityImageRead] = Field(default_factory=list)
    target_amount_cents: int
    committed_cents: int
    deadline: datetime
    date_published: datetime | None
    date_closed: datetime | None
    created_at: datetime
    updated_at: datetime

    @computed_field
    @property
    def funding_status(self) -> FundingStatus:
        """Estat vigent, amb la mateixa prioritat que la cartera i els compromisos."""
        return funding_status(self, datetime.now(UTC))

    @model_validator(mode="after")
    def set_cover_image_from_gallery(self) -> "OpportunityRead":
        if self.images:
            self.cover_image_url = self.images[0].url
        return self

class OpportunityLocationCreate(BaseModel):
    municipality: StorableText = Field(min_length=1, max_length=100)
    province: StorableText = Field(min_length=1, max_length=100)
    country: StorableText = Field(min_length=1, max_length=100)

    @field_validator("municipality", "province", "country")
    @classmethod
    def normalize_component(cls, value: str) -> str:
        normalized = " ".join(value.split())
        if not normalized:
            raise ValueError("Location component is required")
        return normalized

    def as_display_location(self) -> str:
        return f"{self.municipality}, {self.province}, {self.country}"


class RealEstateOpportunityCreate(BaseModel):
    """Dades específiques per crear una oportunitat immobiliària."""

    purpose: RealEstatePurpose
    intended_use: IntendedUse
    asset_type: AssetType
    surface_m2: Annotated[Decimal, Field(gt=0, max_digits=10, decimal_places=2)]
    planned_housing_units: Annotated[StrictInt, Field(gt=0)] | None = None
    estimated_works_end: date | None = None
    estimated_rental_start: date | None = None
    public_latitude: Annotated[Decimal, Field(ge=-90, le=90)] | None = None
    public_longitude: Annotated[Decimal, Field(ge=-180, le=180)] | None = None

    @model_validator(mode="after")
    def validate_conditional_fields(self) -> "RealEstateOpportunityCreate":
        requires_housing_units = self.asset_type in {
            AssetType.RESIDENTIAL,
            AssetType.MIXED,
        }
        if requires_housing_units != (self.planned_housing_units is not None):
            raise ValueError(
                "Planned housing units must match the selected asset type"
            )
        if (
            self.estimated_works_end is not None
            and self.purpose == RealEstatePurpose.ACQUISITION
        ):
            raise ValueError("Estimated works end requires works")
        if (
            self.estimated_rental_start is not None
            and self.intended_use != IntendedUse.RENTAL
        ):
            raise ValueError("Estimated rental start requires rental use")
        if (self.public_latitude is None) != (self.public_longitude is None):
            raise ValueError("Public coordinates must be provided together")
        return self


class BusinessOpportunityCreate(BaseModel):
    """Dades específiques per crear una oportunitat empresarial."""

    sector: BusinessSector
    phase: BusinessPhase
    pre_investment_valuation_cents: AmountCents


class OpportunityCreate(BaseModel):
    type: OpportunityType
    title: StorableText = Field(min_length=1, max_length=255)
    description: StorableText = Field(min_length=1)
    location: OpportunityLocationCreate
    target_amount_cents: AmountCents
    minimum_contribution_cents: AmountCents
    deadline: datetime
    initial_contribution_cents: AmountCents | None = None
    real_estate: RealEstateOpportunityCreate | None = None
    business: BusinessOpportunityCreate | None = None

    @field_validator("title", "description")
    @classmethod
    def normalize_required_text(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("Value is required")
        return normalized

    @field_validator("deadline")
    @classmethod
    def validate_future_deadline(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value <= datetime.now(UTC):
            raise ValueError("Deadline must be in the future")
        return value

    @model_validator(mode="after")
    def validate_initial_contribution(self) -> "OpportunityCreate":
        if self.minimum_contribution_cents > self.target_amount_cents:
            raise ValueError("Minimum contribution cannot exceed target amount")
        if self.initial_contribution_cents is not None and not (
            self.minimum_contribution_cents
            <= self.initial_contribution_cents
            <= self.target_amount_cents
        ):
            raise ValueError("Initial contribution must be within the funding range")
        return self

    @model_validator(mode="after")
    def validate_type_specific_data(self) -> "OpportunityCreate":
        if self.type == OpportunityType.REAL_ESTATE and self.real_estate is None:
            raise ValueError("Real estate data is required")
        if self.type != OpportunityType.REAL_ESTATE and self.real_estate is not None:
            raise ValueError("Real estate data requires a real estate opportunity")
        if self.type == OpportunityType.EQUITY and self.business is None:
            raise ValueError("Business data is required")
        if self.type != OpportunityType.EQUITY and self.business is not None:
            raise ValueError("Business data requires an equity opportunity")
        return self


class RealEstateOpportunityUpdate(BaseModel):
    """Canvis parcials a les dades immobiliàries; els camps absents no canvien.

    Només valida el tipus de cada camp: les regles entre camps es comproven
    sobre l'estat resultant amb `RealEstateOpportunityCreate`.
    """

    model_config = ConfigDict(extra="forbid")

    purpose: RealEstatePurpose | None = None
    intended_use: IntendedUse | None = None
    asset_type: AssetType | None = None
    surface_m2: Annotated[Decimal, Field(gt=0, max_digits=10, decimal_places=2)] | None = None
    planned_housing_units: Annotated[StrictInt, Field(gt=0)] | None = None
    estimated_works_end: date | None = None
    estimated_rental_start: date | None = None
    public_latitude: Annotated[Decimal, Field(ge=-90, le=90)] | None = None
    public_longitude: Annotated[Decimal, Field(ge=-180, le=180)] | None = None


class BusinessOpportunityUpdate(BaseModel):
    """Canvis parcials a les dades empresarials; els camps absents no canvien."""

    model_config = ConfigDict(extra="forbid")

    sector: BusinessSector | None = None
    phase: BusinessPhase | None = None
    pre_investment_valuation_cents: AmountCents | None = None


class OpportunityLocationUpdate(OpportunityLocationCreate):
    model_config = ConfigDict(extra="forbid")


class OpportunityUpdate(BaseModel):
    """Edició parcial d'una oportunitat (US06.2), amb semàntica de PATCH.

    Un camp absent conserva el valor actual; un camp present el substitueix.
    `initial_contribution_cents: null` treu l'aportació inicial. Aquest esquema
    només valida la forma de cada camp i rebutja els desconeguts (el tipus no es
    pot canviar): les regles de la creació s'apliquen a l'estat resultant amb
    `OpportunityCreate`, de manera que una edició que deixaria l'oportunitat
    incoherent falla abans de modificar res.
    """

    model_config = ConfigDict(extra="forbid")

    title: StorableText | None = Field(default=None, min_length=1, max_length=255)
    description: StorableText | None = Field(default=None, min_length=1)
    location: OpportunityLocationUpdate | None = None
    target_amount_cents: AmountCents | None = None
    minimum_contribution_cents: AmountCents | None = None
    deadline: datetime | None = None
    initial_contribution_cents: AmountCents | None = None
    real_estate: RealEstateOpportunityUpdate | None = None
    business: BusinessOpportunityUpdate | None = None
    # Imatges actuals que es conserven, en l'ordre nou; les absents s'esborren.
    # Si no s'envia, es conserven totes. Les pujades noves van al final.
    image_ids: list[StrictInt] | None = None

    @field_validator("image_ids")
    @classmethod
    def reject_repeated_images(cls, value: list[int] | None) -> list[int] | None:
        if value is not None and len(set(value)) != len(value):
            raise ValueError("Images cannot be repeated")
        return value


class RealEstateOpportunityRead(BaseModel):
    """Características del inmueble. Las coordenadas son el punto público aproximado."""

    model_config = ConfigDict(from_attributes=True)

    purpose: RealEstatePurpose
    intended_use: IntendedUse
    asset_type: AssetType
    surface_m2: Decimal
    planned_housing_units: int | None
    estimated_works_end: date | None
    estimated_rental_start: date | None
    public_latitude: Decimal | None
    public_longitude: Decimal | None


class RealEstateOpportunityDetailRead(BaseModel):
    """Detalle público de una oportunidad inmobiliaria (US02.2.1).

    Solo incluye los datos que muestra el detalle: no expone fechas internas
    ni datos privados del promotor.
    """

    id: int
    type: OpportunityType
    status: OpportunityStatus
    title: str
    description: str
    location: str
    cover_image_url: str | None
    saved: bool = False
    images: list[OpportunityImageRead] = Field(default_factory=list)
    target_amount_cents: int
    committed_cents: int
    minimum_contribution_cents: int | None
    deadline: datetime
    date_published: datetime | None
    promoter: PromotingEntityRead
    real_estate: RealEstateOpportunityRead
    # Referencia temporal para que el frontend no dependa del reloj local.
    server_time: datetime

    @model_validator(mode="after")
    def set_cover_image_from_gallery(self) -> "RealEstateOpportunityDetailRead":
        if self.images:
            self.cover_image_url = self.images[0].url
        return self

class BusinessOpportunityRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    sector: BusinessSector
    phase: BusinessPhase
    pre_investment_valuation_cents: int
    equity_offered: Decimal


class BusinessOpportunityDetailRead(BaseModel):
    """Detall d'una oportunitat empresarial accessible sense sessió requerida."""

    id: int
    type: OpportunityType
    status: OpportunityStatus
    title: str
    description: str
    location: str
    cover_image_url: str | None
    saved: bool = False
    images: list[OpportunityImageRead] = Field(default_factory=list)
    target_amount_cents: int
    committed_cents: int
    minimum_contribution_cents: int | None
    date_published: datetime | None
    deadline: datetime
    promoter: PromotingEntityRead
    business: BusinessOpportunityRead
    server_time: datetime

    @model_validator(mode="after")
    def set_cover_image_from_gallery(self) -> "BusinessOpportunityDetailRead":
        if self.images:
            self.cover_image_url = self.images[0].url
        return self


class PromoterOpportunityRead(BaseModel):
    """Una oportunitat de l'entitat promotora, tal com es mostra a «Mis oportunidades»."""

    id: int
    title: str
    type: OpportunityType
    # Estat en el moment de la consulta.
    funding_status: FundingStatus
    target_amount_cents: int
    committed_cents: int
    # Quants usuaris diferents hi han compromès saldo; mai qui són.
    investors_count: int
    deadline: datetime
    # Nul·la mentre l'oportunitat està pendent de revisió: es mostra `created_at`.
    date_published: datetime | None
    created_at: datetime
    # Les pendents de revisió encara no tenen detall públic.
    is_public: bool
    # Si l'entitat encara la pot editar o cancel·lar: pendent de revisió o en
    # finançament, i sense cap aportació d'un altre inversor.
    can_manage: bool
    # Si l'entitat hi pot publicar novetats: mentre és publicada (US06.3).
    can_publish_announcements: bool
    # Nul·la mentre l'adquisició no s'ha completat (US07.2).
    acquisition_completed_at: datetime | None
    # Si l'entitat hi pot repartir fons: amb l'adquisició completada (US08.1).
    can_distribute: bool
    # Total repartit entre els inversors; 0 si encara no n'hi ha cap (US08.2).
    distributed_cents: int


class OpportunityLocationRead(BaseModel):
    municipality: str
    province: str
    country: str


class BusinessOpportunityEditRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    sector: BusinessSector
    phase: BusinessPhase
    pre_investment_valuation_cents: int


class PromoterOpportunityEditRead(BaseModel):
    """Dades actuals d'una oportunitat pròpia, amb la forma del formulari d'edició.

    Els camps coincideixen amb els de `OpportunityCreate`, perquè el frontend pugui
    omplir el mateix formulari de la creació i enviar-ne els canvis.
    """

    id: int
    type: OpportunityType
    status: OpportunityStatus
    funding_status: FundingStatus
    title: str
    description: str
    location: OpportunityLocationRead
    target_amount_cents: int
    committed_cents: int
    minimum_contribution_cents: int | None
    deadline: datetime
    # Aportació inicial vigent de l'entitat; nul si no en té.
    initial_contribution_cents: int | None
    real_estate: RealEstateOpportunityRead | None
    business: BusinessOpportunityEditRead | None
    images: list[OpportunityImageRead]
    date_published: datetime | None
    can_manage: bool
    # Quants usuaris diferents hi han compromès saldo; mai qui són.
    investors_count: int
    # Nul·la mentre l'adquisició no s'ha completat (US07.2).
    acquisition_completed_at: datetime | None
    # Si l'entitat hi pot repartir fons: amb l'adquisició completada (US08.1).
    can_distribute: bool
    # Total repartit entre els inversors; 0 si encara no n'hi ha cap (US08.2).
    distributed_cents: int


class PromoterOpportunitiesSummaryRead(BaseModel):
    # Capital compromès a les oportunitats publicades; les pendents de revisió no hi compten.
    committed_cents: int
    # El mateix recompte que `published_projects_count` al perfil de l'entitat.
    published_count: int
    in_funding_count: int
    pending_review_count: int


class PromoterOpportunitiesRead(BaseModel):
    """Resum i llista de les oportunitats de l'entitat, de la més recent a la més antiga."""

    summary: PromoterOpportunitiesSummaryRead
    opportunities: list[PromoterOpportunityRead]
