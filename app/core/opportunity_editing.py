"""Edició i cancel·lació d'una oportunitat pròpia abans de rebre fons d'altres inversors (US06.2).

Una edició és parcial (PATCH), però el resultat ha de ser una oportunitat tan
vàlida com una de nova: el parche s'aplica sobre l'estat actual i el resultat es
valida amb `OpportunityCreate`, les mateixes regles de la creació. Així una
edició que deixaria l'oportunitat incoherent (un mínim superior a l'objectiu,
un objectiu inferior a l'aportació inicial o al capital ja compromès…) falla
abans de modificar res. L'edició no canvia l'estat: una oportunitat publicada
continua publicada. Cap funció d'aquest mòdul fa `commit()`: la transacció és
de qui les crida.
"""
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import ColumnElement, and_, func, select
from sqlalchemy.orm import Session

from app.core.commitments import (
    InsufficientFunds,
    OpportunityNotFound,
    lock_opportunity,
    retire_commitments_by_user,
)
from app.core.funding import FundingStatus, funding_status
from app.core.media import StagedImage, StoredImage, delete_stored_images, persist_staged_images
from app.core.wallet import lock_wallet
from app.models.business_opportunity import BusinessOpportunity
from app.models.commitment import Commitment
from app.models.opportunity import Opportunity, OpportunityStatus
from app.models.opportunity_image import OpportunityImage
from app.models.real_estate_opportunity import RealEstateOpportunity
from app.schemas.opportunity import OpportunityCreate, OpportunityUpdate

# Estats de finançament en què l'entitat encara gestiona l'oportunitat.
MANAGEABLE_STATUSES = frozenset({FundingStatus.PENDING_REVIEW, FundingStatus.IN_FUNDING})
# Camps de `OpportunityCreate` que una edició pot canviar; `type` no.
EDITABLE_FIELDS = (
    "title",
    "description",
    "location",
    "target_amount_cents",
    "minimum_contribution_cents",
    "deadline",
    "initial_contribution_cents",
    "real_estate",
    "business",
)
# Posicions provisionals per reordenar sense topar amb la restricció única
# (oportunitat, posició), que PostgreSQL comprova fila a fila.
REORDER_OFFSET = 1_000_000


class OpportunityEditError(Exception):
    """L'edició no s'ha pogut fer; no s'ha modificat cap dada."""


class OpportunityNotManageable(OpportunityEditError):
    def __init__(self, opportunity_id: int) -> None:
        super().__init__(f"Opportunity {opportunity_id} can no longer be modified")
        self.opportunity_id = opportunity_id


class UnknownImages(OpportunityEditError):
    def __init__(self, image_ids: Sequence[int]) -> None:
        super().__init__("Images do not belong to the opportunity")
        self.image_ids = list(image_ids)


class NoImagesLeft(OpportunityEditError):
    def __init__(self) -> None:
        super().__init__("At least one image is required")


class NothingToUpdate(OpportunityEditError):
    def __init__(self) -> None:
        super().__init__("At least one change is required")


class TargetBelowCommitted(OpportunityEditError):
    def __init__(self, target_cents: int, committed_cents: int) -> None:
        super().__init__("Target amount cannot be below the committed capital")
        self.target_cents = target_cents
        self.committed_cents = committed_cents


# --- Regles pures ---------------------------------------------------------------


def is_manageable(opportunity: Opportunity, *, has_external_commitments: bool, now: datetime) -> bool:
    """Si l'entitat encara pot editar o cancel·lar l'oportunitat.

    Ho pot fer mentre està pendent de revisió o en finançament i cap altre
    inversor hi té un compromís vigent: les aportacions de la mateixa entitat
    (la inicial i les posteriors) no ho impedeixen, ni les retirades. Una
    oportunitat rebutjada, tancada, finançada o vençuda ja no.
    """
    if has_external_commitments:
        return False
    return funding_status(opportunity, now) in MANAGEABLE_STATUSES


def ensure_manageable(
    opportunity: Opportunity, *, has_external_commitments: bool, now: datetime
) -> None:
    """Com `is_manageable`; cal cridar-la amb l'oportunitat bloquejada."""
    if not is_manageable(opportunity, has_external_commitments=has_external_commitments, now=now):
        raise OpportunityNotManageable(opportunity.id)


def split_location(location: str) -> dict[str, str]:
    """Components de la ubicació desada com a «municipi, província, país».

    Una coma dins del municipi es conserva: només se separen els dos últims
    components. Una ubicació antiga sense components queda sencera al municipi.
    """
    parts = location.rsplit(", ", 2)
    if len(parts) != 3:
        return {"municipality": location, "province": "", "country": ""}
    municipality, province, country = parts
    return {"municipality": municipality, "province": province, "country": country}


def current_state(opportunity: Opportunity, promoter_contribution_cents: int) -> dict:
    """Estat actual de l'oportunitat amb la forma de `OpportunityCreate`."""
    real_estate = opportunity.real_estate
    business = opportunity.business
    return {
        "type": opportunity.type,
        "title": opportunity.title,
        "description": opportunity.description,
        "location": split_location(opportunity.location),
        "target_amount_cents": opportunity.target_amount_cents,
        "minimum_contribution_cents": opportunity.minimum_contribution_cents,
        "deadline": opportunity.deadline,
        "initial_contribution_cents": promoter_contribution_cents or None,
        "real_estate": None
        if real_estate is None
        else {
            "purpose": real_estate.purpose,
            "intended_use": real_estate.intended_use,
            "asset_type": real_estate.asset_type,
            "surface_m2": real_estate.surface_m2,
            "planned_housing_units": real_estate.planned_housing_units,
            "estimated_works_end": real_estate.estimated_works_end,
            "estimated_rental_start": real_estate.estimated_rental_start,
            "public_latitude": real_estate.public_latitude,
            "public_longitude": real_estate.public_longitude,
        },
        "business": None
        if business is None
        else {
            "sector": business.sector,
            "phase": business.phase,
            "pre_investment_valuation_cents": business.pre_investment_valuation_cents,
        },
    }


def merge_update(state: dict, update: OpportunityUpdate) -> dict:
    """Aplica el parche sobre l'estat actual, sense validar-lo.

    Els camps absents del parche conserven el valor actual. Les dades del tipus
    es fusionen camp a camp: canviar la superfície no obliga a reenviar la resta.
    """
    merged = {
        name: dict(value) if isinstance(value, dict) else value for name, value in state.items()
    }
    changes = update.model_dump(exclude_unset=True, exclude={"image_ids"})
    for name, value in changes.items():
        current = merged.get(name)
        if name in ("real_estate", "business") and isinstance(value, dict) and current:
            merged[name] = {**current, **value}
        else:
            merged[name] = value
    return merged


def ensure_target_covers_commitments(
    result: OpportunityCreate, other_commitments_cents: int
) -> None:
    """Comprova que l'objectiu resultant cobreix tot el capital que quedarà compromès.

    `OpportunityCreate` ja limita l'aportació inicial a l'objectiu, però l'entitat
    pot haver fet aportacions posteriors (`other_commitments_cents`) que també
    compten. Igual que a la creació, arribar just a l'objectiu és vàlid.
    """
    committed_cents = other_commitments_cents + (result.initial_contribution_cents or 0)
    if result.target_amount_cents < committed_cents:
        raise TargetBelowCommitted(result.target_amount_cents, committed_cents)


def has_changes(state: dict, result: OpportunityCreate) -> bool:
    """Si l'estat validat difereix de l'actual en algun camp editable."""
    validated = result.model_dump()
    return any(validated[name] != state[name] for name in EDITABLE_FIELDS)


@dataclass(frozen=True)
class ImagePlan:
    kept: list[OpportunityImage]
    removed: list[OpportunityImage]
    new_count: int

    @property
    def changes(self) -> bool:
        return bool(self.removed) or self.new_count > 0 or [
            image.position for image in self.kept
        ] != list(range(len(self.kept)))


def plan_images(
    current: Sequence[OpportunityImage], keep_ids: list[int] | None, new_count: int
) -> ImagePlan:
    """Decideix quines imatges es conserven, en quin ordre i quines s'esborren.

    Sense `keep_ids` es conserven totes en l'ordre actual. Un id que no és de
    l'oportunitat és un error, i la galeria resultant ha de tenir alguna imatge,
    igual que a la creació.
    """
    ordered = sorted(current, key=lambda image: image.position)
    if keep_ids is None:
        kept = ordered
    else:
        by_id = {image.id: image for image in ordered}
        unknown = [image_id for image_id in keep_ids if image_id not in by_id]
        if unknown:
            raise UnknownImages(unknown)
        kept = [by_id[image_id] for image_id in keep_ids]
    if not kept and new_count == 0:
        raise NoImagesLeft()
    kept_ids = {image.id for image in kept}
    removed = [image for image in ordered if image.id not in kept_ids]
    return ImagePlan(kept=kept, removed=removed, new_count=new_count)


# --- Transacció -----------------------------------------------------------------


def blocking_commitments(opportunity_id, promoter_id) -> ColumnElement[bool]:
    """Compromisos vigents que impedeixen gestionar l'oportunitat: els d'altres inversors.

    Una sola definició per a la comprovació amb bloqueig i per a «Mis
    oportunidades», perquè l'indicador i l'edició no puguin discrepar. Els
    arguments són valors o les columnes `Opportunity.id` i `Opportunity.user_id`
    d'una consulta correlada.
    """
    return and_(
        Commitment.opportunity_id == opportunity_id,
        Commitment.user_id != promoter_id,
        Commitment.retired_at.is_(None),
    )


def current_initial_contribution(opportunity_id) -> ColumnElement[bool]:
    """L'aportació inicial vigent de l'entitat; n'hi ha, com a molt, una."""
    return and_(
        Commitment.opportunity_id == opportunity_id,
        Commitment.is_initial.is_(True),
        Commitment.retired_at.is_(None),
    )


def has_external_commitments(db: Session, opportunity: Opportunity) -> bool:
    """Si algun altre inversor hi té un compromís vigent."""
    return db.scalar(
        select(
            select(Commitment.id)
            .where(blocking_commitments(opportunity.id, opportunity.user_id))
            .exists()
        )
    )


def lock_initial_contribution(db: Session, opportunity: Opportunity) -> Commitment | None:
    """Bloqueja l'aportació inicial vigent de l'entitat, si en té."""
    return db.scalar(
        select(Commitment)
        .where(current_initial_contribution(opportunity.id))
        .order_by(Commitment.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )


def lock_own_opportunity(db: Session, *, user_id: int, opportunity_id: int) -> Opportunity:
    """Bloqueja l'oportunitat si és de l'usuari; la d'una altra entitat no existeix per a ell."""
    opportunity = lock_opportunity(db, opportunity_id)
    if opportunity.user_id != user_id:
        raise OpportunityNotFound(opportunity_id)
    return opportunity


def adjust_promoter_contribution(
    db: Session,
    opportunity: Opportunity,
    initial: Commitment | None,
    new_cents: int,
    now: datetime,
) -> None:
    """Deixa l'aportació inicial de l'entitat en `new_cents` i reajusta el saldo.

    Només es crida sense compromisos vigents d'altres inversors. Les aportacions
    posteriors de l'entitat no es toquen: el capital compromès de l'oportunitat
    canvia només en la diferència de l'aportació inicial. L'import es modifica al mateix compromís; si passa a zero, el compromís es
    marca com a retirat, com a la US03.2, en lloc d'esborrar-lo; si no n'hi havia,
    se'n crea un de nou com a aportació inicial. Bloqueja el wallet després de
    l'oportunitat, el mateix ordre que les reserves.
    """
    current_cents = initial.amount_cents if initial else 0
    delta = new_cents - current_cents
    if delta == 0:
        return
    wallet = lock_wallet(db, opportunity.user_id)
    available_cents = wallet.available_cents if wallet else 0
    if delta > available_cents:
        raise InsufficientFunds(delta, available_cents)

    wallet.available_cents -= delta
    wallet.committed_cents += delta
    opportunity.committed_cents += delta
    if initial is None:
        db.add(
            Commitment(
                user_id=opportunity.user_id,
                opportunity_id=opportunity.id,
                amount_cents=new_cents,
                is_initial=True,
            )
        )
    elif new_cents == 0:
        initial.retired_at = now
    else:
        initial.amount_cents = new_cents


def apply_fields(opportunity: Opportunity, result: OpportunityCreate) -> None:
    opportunity.title = result.title
    opportunity.description = result.description
    opportunity.location = result.location.as_display_location()
    opportunity.target_amount_cents = result.target_amount_cents
    opportunity.minimum_contribution_cents = result.minimum_contribution_cents
    opportunity.deadline = result.deadline
    if result.real_estate is not None:
        values = result.real_estate.model_dump()
        if opportunity.real_estate is None:
            opportunity.real_estate = RealEstateOpportunity(**values)
        else:
            for name, value in values.items():
                setattr(opportunity.real_estate, name, value)
    if result.business is not None:
        values = result.business.model_dump()
        if opportunity.business is None:
            opportunity.business = BusinessOpportunity(**values)
        else:
            for name, value in values.items():
                setattr(opportunity.business, name, value)


def apply_images(
    db: Session, opportunity: Opportunity, plan: ImagePlan, staged: Sequence[StagedImage]
) -> list[StoredImage]:
    """Aplica el pla d'imatges i retorna els fitxers nous ja desats.

    Els fitxers de les imatges esborrades no es toquen: qui crida els elimina
    després del `commit()`, perquè un rollback no els pugui haver perdut.
    """
    opportunity.images = list(plan.kept)
    db.flush()
    # Primer a posicions lliures i després a les definitives: l'ordre de les
    # actualitzacions d'un flush no està garantit.
    for position, image in enumerate(plan.kept):
        image.position = REORDER_OFFSET + position
    db.flush()
    for position, image in enumerate(plan.kept):
        image.position = position

    stored: list[StoredImage] = []
    if staged:
        stored = persist_staged_images(staged, opportunity.id)
    try:
        for offset, stored_image in enumerate(stored):
            opportunity.images.append(
                OpportunityImage(
                    storage_key=stored_image.storage_key,
                    content_type=stored_image.content_type,
                    size_bytes=stored_image.size_bytes,
                    position=len(plan.kept) + offset,
                )
            )
        db.flush()
    except Exception:
        delete_stored_images(stored)
        raise
    return stored


@dataclass(frozen=True)
class EditResult:
    opportunity: Opportunity
    # Fitxers nous, per esborrar-los si la transacció no es confirma.
    stored_images: list[StoredImage]
    # Fitxers de les imatges esborrades, per eliminar-los després del commit.
    removed_storage_keys: list[str]
    changed: bool


def edit_opportunity(
    db: Session,
    *,
    user_id: int,
    opportunity_id: int,
    update: OpportunityUpdate,
    staged_images: Sequence[StagedImage],
) -> EditResult:
    """Edita una oportunitat pròpia dins la transacció de qui la crida.

    Bloqueja l'oportunitat abans de comprovar que encara és gestionable: una
    aportació simultània d'un altre inversor l'ha de bloquejar també, així que o
    bé arriba abans (i l'edició falla) o bé espera que l'edició acabi. Totes les
    validacions es fan abans de la primera escriptura. L'estat no canvia: una
    oportunitat publicada continua publicada i en finançament.

    Llança `OpportunityNotFound`, `OpportunityNotManageable`,
    `pydantic.ValidationError` (estat resultant invàlid), `TargetBelowCommitted`,
    `UnknownImages`, `NoImagesLeft`, `NothingToUpdate` o `InsufficientFunds`.
    """
    if not update.model_fields_set and not staged_images:
        raise NothingToUpdate()

    opportunity = lock_own_opportunity(db, user_id=user_id, opportunity_id=opportunity_id)
    # L'hora es pren amb el bloqueig ja obtingut: una espera no la pot desfasar.
    now = datetime.now(UTC)
    ensure_manageable(
        opportunity,
        has_external_commitments=has_external_commitments(db, opportunity),
        now=now,
    )

    initial = lock_initial_contribution(db, opportunity)
    initial_cents = initial.amount_cents if initial else 0
    state = current_state(opportunity, initial_cents)
    result = OpportunityCreate.model_validate(merge_update(state, update))
    # Sense altres inversors, la resta del capital són aportacions posteriors de l'entitat.
    ensure_target_covers_commitments(result, opportunity.committed_cents - initial_cents)
    plan = plan_images(opportunity.images, update.image_ids, len(staged_images))

    changed = has_changes(state, result) or plan.changes
    if not changed:
        return EditResult(opportunity, [], [], changed=False)

    # Una decisió de moderació presa sobre la versió anterior ja no és vàlida (US07.1).
    opportunity.version += 1
    adjust_promoter_contribution(
        db, opportunity, initial, result.initial_contribution_cents or 0, now
    )
    apply_fields(opportunity, result)
    removed_keys = [image.storage_key for image in plan.removed]
    stored = apply_images(db, opportunity, plan, staged_images)
    db.flush()
    return EditResult(opportunity, stored, removed_keys, changed=True)


def cancel_opportunity(db: Session, *, user_id: int, opportunity_id: int) -> Opportunity:
    """Cancel·la una oportunitat pròpia dins la transacció de qui la crida.

    Sota les mateixes condicions que l'edició: pendent de revisió o en
    finançament i sense compromisos vigents d'altres inversors. Bloqueja
    l'oportunitat abans de comprovar-ho, de manera que una aportació simultània
    o bé arriba abans (i la cancel·lació falla) o bé espera i la troba ja
    cancel·lada. Retorna al saldo disponible de l'entitat tots els seus
    compromisos vigents, inclosa l'aportació inicial, i deixa l'oportunitat
    cancel·lada: ja no és pública ni admet aportacions. Una segona cancel·lació
    ja no la troba gestionable i no torna a abonar res.

    Llança `OpportunityNotFound`, `OpportunityNotManageable` o `WalletNotFound`
    (hi ha imports per retornar però l'entitat no té wallet) sense haver
    modificat res.
    """
    opportunity = lock_own_opportunity(db, user_id=user_id, opportunity_id=opportunity_id)
    # L'hora es pren amb el bloqueig ja obtingut: una espera no la pot desfasar.
    now = datetime.now(UTC)
    ensure_manageable(
        opportunity,
        has_external_commitments=has_external_commitments(db, opportunity),
        now=now,
    )
    retire_commitments_by_user(db, user_id=user_id, opportunity=opportunity, now=now)
    opportunity.status = OpportunityStatus.CANCELLED
    db.flush()
    return opportunity


# --- Consultes per a «Mis oportunidades» -----------------------------------------

# Correlades amb `Opportunity`, per llistar-les sense una consulta per oportunitat.
external_commitments_exist = (
    select(Commitment.id)
    .where(blocking_commitments(Opportunity.id, Opportunity.user_id))
    .correlate(Opportunity)
    .exists()
)
# Import de l'aportació inicial vigent; zero si no n'hi ha.
promoter_contribution = (
    select(func.coalesce(func.sum(Commitment.amount_cents), 0))
    .where(current_initial_contribution(Opportunity.id))
    .correlate(Opportunity)
    .scalar_subquery()
)
