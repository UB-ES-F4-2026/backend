"""Crear, consultar, editar i cancel·lar oportunitats d'inversió."""
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated

from fastapi import (
    APIRouter,
    File,
    Form,
    HTTPException,
    Query,
    Response,
    UploadFile,
    status,
)
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse
from pydantic import ValidationError
from sqlalchemy import and_, func, or_, select, delete
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import contains_eager, joinedload

from app.api.deps import CurrentUser, DbSession, OptionalCurrentUser
from app.api.routes.commitments import is_public
from app.api.routes.promoting_entity import published_projects_count, to_read
from app.core.announcements import accepts_announcements
from app.core.commitments import CommitmentError, InsufficientFunds, OpportunityNotFound
from app.core.distributions import accepts_distributions, distributed_cents
from app.core.funding import FundingStatus, funding_status
from app.core import media
from app.core.media import (
    InvalidImage,
    delete_staged_images,
    delete_storage_keys,
    delete_stored_images,
    stage_images,
)
from app.core.name_search import search_by_title
from app.core.saved_opportunities import can_save_opportunity
from app.core.opportunity_creation import create_pending_opportunity
from app.core.opportunity_editing import (
    EditResult,
    NoImagesLeft,
    NothingToUpdate,
    OpportunityNotManageable,
    TargetBelowCommitted,
    UnknownImages,
    cancel_opportunity,
    edit_opportunity,
    external_commitments_exist,
    has_external_commitments,
    is_manageable,
    promoter_contribution,
    split_location,
)
from app.models.saved_opportunity import SavedOpportunity
from app.models.commitment import Commitment
from app.models.opportunity import Opportunity, OpportunityStatus, OpportunityType
from app.models.opportunity_image import OpportunityImage
from app.models.promoting_entity import PromotingEntity
from app.schemas.opportunity import (
    BusinessOpportunityDetailRead,
    BusinessOpportunityEditRead,
    BusinessOpportunityRead,
    OpportunityCreate,
    OpportunityImageRead,
    OpportunityLocationRead,
    OpportunityUpdate,
    PromoterOpportunitiesRead,
    PromoterOpportunitiesSummaryRead,
    PromoterOpportunityEditRead,
    PromoterOpportunityRead,
    RealEstateOpportunityDetailRead,
    OpportunityRead,
    RealEstateOpportunityRead,
)

router = APIRouter(prefix="/api/opportunities", tags=["opportunities"])
# Consultes de l'entitat promotora autenticada sobre les seves pròpies oportunitats.
me_router = APIRouter(prefix="/api/me/opportunities", tags=["opportunities"])

PROMOTER_REQUIRED = "A promoting entity is required"
OPPORTUNITY_NOT_FOUND = "Opportunity not found"
NOT_MANAGEABLE = "Opportunity can no longer be modified"
INSUFFICIENT_BALANCE = "Insufficient available balance"

# Usuaris diferents amb algun compromís vigent a l'oportunitat, inclosa
# l'aportació inicial de l'entitat promotora; els retirats no compten.
# Només el nombre: no s'exposa qui són.
investors_count = (
    select(func.count(func.distinct(Commitment.user_id)))
    .where(Commitment.opportunity_id == Opportunity.id, Commitment.retired_at.is_(None))
    .correlate(Opportunity)
    .scalar_subquery()
)


@router.post("", response_model=OpportunityRead, status_code=status.HTTP_201_CREATED)
async def create_opportunity(
    current_user: CurrentUser,
    db: DbSession,
    metadata: str = Form(),
    images: list[UploadFile] = File(),
) -> Opportunity:
    try:
        body = OpportunityCreate.model_validate_json(metadata)
    except ValidationError as exception:
        raise RequestValidationError(exception.errors()) from exception

    if db.get(PromotingEntity, current_user.id) is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="A promoting entity is required to create opportunities",
        )
    staged_images = []
    stored_images = []
    try:
        staged_images = await stage_images(images)
        opportunity, stored_images = create_pending_opportunity(
            db,
            user_id=current_user.id,
            body=body,
            staged_images=staged_images,
        )
        db.commit()
    except InvalidImage as exception:
        db.rollback()
        delete_staged_images(staged_images)
        delete_stored_images(stored_images)
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exception),
        ) from None
    except InsufficientFunds:
        db.rollback()
        delete_staged_images(staged_images)
        delete_stored_images(stored_images)
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Insufficient available balance",
        ) from None
    except CommitmentError:
        db.rollback()
        delete_staged_images(staged_images)
        delete_stored_images(stored_images)
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Initial contribution could not be reserved",
        ) from None
    except Exception:
        db.rollback()
        delete_staged_images(staged_images)
        delete_stored_images(stored_images)
        raise
    db.refresh(opportunity)
    return opportunity


def ensure_promoter(db: DbSession, user_id: int) -> None:
    if db.get(PromotingEntity, user_id) is None:
        raise HTTPException(status.HTTP_403_FORBIDDEN, PROMOTER_REQUIRED)


def to_edit_read(db: DbSession, opportunity: Opportunity) -> PromoterOpportunityEditRead:
    """Dades actuals per al formulari d'edició, dins la transacció de qui la crida."""
    now = datetime.now(UTC)
    contribution = db.scalar(
        select(promoter_contribution).where(Opportunity.id == opportunity.id)
    )
    return PromoterOpportunityEditRead(
        id=opportunity.id,
        type=opportunity.type,
        status=opportunity.status,
        funding_status=funding_status(opportunity, now),
        title=opportunity.title,
        description=opportunity.description,
        location=OpportunityLocationRead(**split_location(opportunity.location)),
        target_amount_cents=opportunity.target_amount_cents,
        committed_cents=opportunity.committed_cents,
        minimum_contribution_cents=opportunity.minimum_contribution_cents,
        deadline=opportunity.deadline,
        initial_contribution_cents=contribution or None,
        real_estate=None
        if opportunity.real_estate is None
        else RealEstateOpportunityRead.model_validate(opportunity.real_estate),
        business=None
        if opportunity.business is None
        else BusinessOpportunityEditRead.model_validate(opportunity.business),
        images=[
            OpportunityImageRead.model_validate(image)
            for image in sorted(opportunity.images, key=lambda image: image.position)
        ],
        date_published=opportunity.date_published,
        can_manage=is_manageable(
            opportunity,
            has_external_commitments=has_external_commitments(db, opportunity),
            now=now,
        ),
        investors_count=db.scalar(
            select(investors_count).where(Opportunity.id == opportunity.id)
        ),
        acquisition_completed_at=opportunity.acquisition_completed_at,
        can_distribute=accepts_distributions(opportunity),
        distributed_cents=db.scalar(
            select(distributed_cents).where(Opportunity.id == opportunity.id)
        ),
    )


@router.patch("/{opportunity_id}", response_model=PromoterOpportunityEditRead)
async def update_opportunity(
    opportunity_id: int,
    current_user: CurrentUser,
    db: DbSession,
    response: Response,
    metadata: str = Form(),
    images: list[UploadFile] = File(default=[]),
) -> PromoterOpportunityEditRead:
    """Edita una oportunitat pròpia mentre cap altre inversor hi ha compromès saldo (US06.2).

    Multipart, com la creació: `metadata` és un `OpportunityUpdate` en JSON amb
    només els camps que canvien, i `images` les imatges noves, que s'afegeixen
    al final de la galeria. Falla tan aviat com pot i sense canvis parcials: la
    forma del cos, l'entitat promotora i les imatges noves es comproven abans de
    bloquejar l'oportunitat; la propietat, si encara és gestionable i la
    coherència de l'estat resultant, abans de la primera escriptura. L'estat no
    canvia: una oportunitat publicada continua publicada.
    """
    response.headers["Cache-Control"] = "no-store"
    try:
        update = OpportunityUpdate.model_validate_json(metadata)
    except ValidationError as exception:
        raise RequestValidationError(exception.errors()) from exception
    ensure_promoter(db, current_user.id)
    try:
        staged_images = await stage_images(images, required=False)
    except InvalidImage as exception:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exception)) from None

    result: EditResult | None = None
    try:
        result = edit_opportunity(
            db,
            user_id=current_user.id,
            opportunity_id=opportunity_id,
            update=update,
            staged_images=staged_images,
        )
        read = to_edit_read(db, result.opportunity)
        db.commit()
    except Exception as exception:
        db.rollback()
        delete_staged_images(staged_images)
        if result is not None:
            delete_stored_images(result.stored_images)
        raise edit_http_error(exception) from None
    # Els fitxers esborrats només desapareixen un cop la base de dades ho ha confirmat.
    delete_storage_keys(result.removed_storage_keys)
    return read


def edit_http_error(exception: Exception) -> Exception:
    """Resposta HTTP d'un error previst de l'edició; la resta es propaga tal qual."""
    if isinstance(exception, OpportunityNotFound):
        return HTTPException(status.HTTP_404_NOT_FOUND, OPPORTUNITY_NOT_FOUND)
    if isinstance(exception, OpportunityNotManageable):
        return HTTPException(status.HTTP_409_CONFLICT, NOT_MANAGEABLE)
    if isinstance(exception, InsufficientFunds):
        return HTTPException(status.HTTP_409_CONFLICT, INSUFFICIENT_BALANCE)
    if isinstance(exception, ValidationError):
        # L'estat resultant no compleix les regles de la creació.
        return RequestValidationError(exception.errors())
    if isinstance(
        exception, (TargetBelowCommitted, UnknownImages, NoImagesLeft, NothingToUpdate)
    ):
        return HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exception))
    return exception


@router.post("/{opportunity_id}/cancel", response_model=PromoterOpportunityEditRead)
def cancel_own_opportunity(
    opportunity_id: int,
    current_user: CurrentUser,
    db: DbSession,
    response: Response,
) -> PromoterOpportunityEditRead:
    """Cancel·la una oportunitat pròpia i retorna a l'entitat els seus imports (US06.2).

    Sota les mateixes condicions que l'edició: pendent de revisió o en
    finançament i sense compromisos vigents d'altres inversors. En una sola
    transacció, l'oportunitat passa a cancel·lada (deixa de ser pública i
    d'admetre aportacions) i els compromisos vigents de l'entitat tornen al seu
    saldo disponible. Una oportunitat ja cancel·lada no es pot tornar a
    cancel·lar (409): els imports no s'abonen dues vegades. Retorna les dades
    de l'oportunitat cancel·lada.
    """
    response.headers["Cache-Control"] = "no-store"
    ensure_promoter(db, current_user.id)
    try:
        opportunity = cancel_opportunity(
            db, user_id=current_user.id, opportunity_id=opportunity_id
        )
        read = to_edit_read(db, opportunity)
        db.commit()
    except Exception as exception:
        db.rollback()
        raise edit_http_error(exception) from None
    return read


@router.get("/{opportunity_id}/images/{image_id}")
def get_opportunity_image(
    opportunity_id: int,
    image_id: int,
    current_user: OptionalCurrentUser,
    db: DbSession,
) -> FileResponse:
    image = db.scalar(
        select(OpportunityImage).where(
            OpportunityImage.id == image_id,
            OpportunityImage.opportunity_id == opportunity_id,
        )
    )
    if image is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Image not found")

    opportunity = db.get(Opportunity, image.opportunity_id)
    is_public = opportunity.status in {
        OpportunityStatus.PUBLISHED,
        OpportunityStatus.CLOSED,
    }
    is_owner = current_user is not None and current_user.id == opportunity.user_id
    is_moderator = current_user is not None and current_user.is_moderator
    if not is_public and not is_owner and not is_moderator:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Image not found")

    image_path = media.MEDIA_ROOT / image.storage_key
    if not image_path.is_file():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Image not found")
    return FileResponse(
        image_path, media_type=image.content_type,
        headers={"Cache-Control": "no-store"} if not is_public else None,
    )


def available_opportunity_filter():
    return and_(
        Opportunity.status == OpportunityStatus.PUBLISHED,
        Opportunity.deadline > datetime.now(UTC),
        Opportunity.committed_cents < Opportunity.target_amount_cents,
        Opportunity.date_closed.is_(None),
    )


@router.get("", response_model=list[OpportunityRead])
def get_opportunities(
    db: DbSession,
    current_user: OptionalCurrentUser,
    response: Response,
    name: Annotated[str | None, Query(max_length=255)] = None,
    saved_only: bool = False,
    opportunity_type: Annotated[
        OpportunityType | None, Query(alias="type")
    ] = None,
) -> list[OpportunityRead]:
    response.headers["Cache-Control"] = "no-store"
    if saved_only and current_user is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid or missing session")
    if saved_only:
        filters = [
            Opportunity.status.in_([OpportunityStatus.PUBLISHED, OpportunityStatus.CLOSED]),
            select(SavedOpportunity.user_id).where(
                SavedOpportunity.user_id == current_user.id,
                SavedOpportunity.opportunity_id == Opportunity.id,
            ).exists(),
        ]
    else:
        filters = [available_opportunity_filter()]
    if opportunity_type is not None:
        filters.append(Opportunity.type == opportunity_type)

    opportunities = db.scalars(
        select(Opportunity)
        .where(*filters)
        .order_by(Opportunity.created_at.desc())
    ).all()

    if name is not None and name.strip():
        opportunities = search_by_title(
            query=name, items=opportunities, title=lambda opportunity: opportunity.title,
        )
    saved_ids = set(db.scalars(
        select(SavedOpportunity.opportunity_id).where(
            SavedOpportunity.user_id == current_user.id,
            SavedOpportunity.opportunity_id.in_([item.id for item in opportunities]),
        )
    )) if current_user is not None and opportunities else set()
    return [OpportunityRead.model_validate(item).model_copy(
        update={"saved": item.id in saved_ids}
    ) for item in opportunities]


@router.get(
    "/{opportunity_id}",
    response_model=RealEstateOpportunityDetailRead | BusinessOpportunityDetailRead,
)
def get_opportunity(
    opportunity_id: int, db: DbSession, current_user: OptionalCurrentUser, response: Response
) -> RealEstateOpportunityDetailRead | BusinessOpportunityDetailRead:
    response.headers["Cache-Control"] = "no-store"
    saved = current_user is not None and db.get(
        SavedOpportunity, (current_user.id, opportunity_id)
    ) is not None
    return read_opportunity_detail(opportunity_id, db, saved=saved)


def read_opportunity_detail(
    opportunity_id: int, db: DbSession, *, include_non_public: bool = False,
    saved: bool = False,
) -> RealEstateOpportunityDetailRead | BusinessOpportunityDetailRead:
    """Mateixa fitxa per al catàleg i la consulta restringida de moderació.

    Només la ruta protegida amb CurrentModerator habilita include_non_public;
    aquest argument no forma part de cap paràmetre HTTP.
    """
    visibility = [] if include_non_public else [
        Opportunity.status.in_([OpportunityStatus.PUBLISHED, OpportunityStatus.CLOSED])
    ]
    row = db.execute(
        select(Opportunity, published_projects_count)
        .join(Opportunity.real_estate)
        .join(Opportunity.promoter)
        .options(
            contains_eager(Opportunity.real_estate), contains_eager(Opportunity.promoter)
        )
        .where(
            Opportunity.id == opportunity_id,
            Opportunity.type == OpportunityType.REAL_ESTATE,
            *visibility,
        )
    ).one_or_none()
    if row is not None:
        opportunity, count = row
        return RealEstateOpportunityDetailRead(
            id=opportunity.id,
            saved=saved,
            type=opportunity.type,
            status=opportunity.status,
            title=opportunity.title,
            description=opportunity.description,
            location=opportunity.location,
            cover_image_url=opportunity.cover_image_url,
            images=opportunity.images,
            target_amount_cents=opportunity.target_amount_cents,
            committed_cents=opportunity.committed_cents,
            minimum_contribution_cents=opportunity.minimum_contribution_cents,
            deadline=opportunity.deadline,
            date_published=opportunity.date_published,
            promoter=to_read(opportunity.promoter, count),
            real_estate=RealEstateOpportunityRead.model_validate(
                opportunity.real_estate
            ),
            server_time=datetime.now(UTC),
        )

    equity_opportunity_id = db.scalar(
        select(Opportunity.id).where(
            Opportunity.id == opportunity_id,
            Opportunity.type == OpportunityType.EQUITY,
            *visibility,
        )
    )
    if equity_opportunity_id is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Oportunidad no disponible",
        )

    row = db.execute(
        select(Opportunity, published_projects_count)
        .join(Opportunity.business)
        .join(Opportunity.promoter)
        .options(
            contains_eager(Opportunity.business),
            contains_eager(Opportunity.promoter),
        )
        .where(
            Opportunity.id == opportunity_id,
            Opportunity.type == OpportunityType.EQUITY,
            *visibility,
        )
    ).one_or_none()
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Oportunidad no disponible",
        )

    opportunity, count = row
    business = opportunity.business
    if business is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Oportunidad no disponible",
        )
    target_amount = Decimal(opportunity.target_amount_cents)
    pre_investment_valuation = Decimal(business.pre_investment_valuation_cents)
    equity_offered = target_amount / (
        pre_investment_valuation + target_amount
    ) * Decimal(100)
    return BusinessOpportunityDetailRead(
        id=opportunity.id,
        saved=saved,
        type=opportunity.type,
        status=opportunity.status,
        title=opportunity.title,
        description=opportunity.description,
        location=opportunity.location,
        cover_image_url=opportunity.cover_image_url,
        images=opportunity.images,
        target_amount_cents=opportunity.target_amount_cents,
        committed_cents=opportunity.committed_cents,
        minimum_contribution_cents=opportunity.minimum_contribution_cents,
        date_published=opportunity.date_published,
        deadline=opportunity.deadline,
        promoter=to_read(opportunity.promoter, count),
        business=BusinessOpportunityRead(
            sector=business.sector,
            phase=business.phase,
            pre_investment_valuation_cents=business.pre_investment_valuation_cents,
            equity_offered=equity_offered,
        ),
        server_time=datetime.now(UTC),
    )


@me_router.get("", response_model=PromoterOpportunitiesRead)
def get_my_opportunities(
    current_user: CurrentUser,
    db: DbSession,
    response: Response,
) -> PromoterOpportunitiesRead:
    """Oportunitats de l'entitat promotora de l'usuari autenticat.

    Llista les publicades, també les finançades, vençudes o tancades, les
    pendents de revisió i les rebutjades (US07.1); les cancel·lades no hi surten.
    «Publicada» vol dir amb data de publicació, el mateix criteri que
    `published_projects_count` al perfil de l'entitat. Les pendents de revisió i
    les rebutjades es llisten però no compten al capital compromès ni com a
    publicades; el recompte de pendents només compta les que esperen revisió.
    """
    response.headers["Cache-Control"] = "no-store"
    ensure_promoter(db, current_user.id)

    rows = db.execute(
        select(Opportunity, investors_count, external_commitments_exist, distributed_cents)
        .where(
            Opportunity.user_id == current_user.id,
            Opportunity.status != OpportunityStatus.CANCELLED,
            or_(
                Opportunity.date_published.is_not(None),
                Opportunity.status.in_([OpportunityStatus.DRAFT, OpportunityStatus.REJECTED]),
            ),
        )
        # Les dades de tipus decideixen si l'oportunitat té detall públic.
        .options(joinedload(Opportunity.real_estate), joinedload(Opportunity.business))
        # Una pendent de revisió o rebutjada no té data de publicació: s'ordena per la de creació.
        .order_by(
            func.coalesce(Opportunity.date_published, Opportunity.created_at).desc(),
            Opportunity.id.desc(),
        )
    ).all()

    now = datetime.now(UTC)
    opportunities = [
        PromoterOpportunityRead(
            id=opportunity.id,
            title=opportunity.title,
            type=opportunity.type,
            funding_status=funding_status(opportunity, now),
            target_amount_cents=opportunity.target_amount_cents,
            committed_cents=opportunity.committed_cents,
            investors_count=count,
            deadline=opportunity.deadline,
            date_published=opportunity.date_published,
            created_at=opportunity.created_at,
            is_public=is_public(opportunity),
            can_manage=is_manageable(
                opportunity, has_external_commitments=has_external, now=now
            ),
            can_publish_announcements=accepts_announcements(opportunity),
            acquisition_completed_at=opportunity.acquisition_completed_at,
            can_distribute=accepts_distributions(opportunity),
            distributed_cents=distributed,
        )
        for opportunity, count, has_external, distributed in rows
    ]
    published = [item for item in opportunities if item.date_published is not None]
    return PromoterOpportunitiesRead(
        summary=PromoterOpportunitiesSummaryRead(
            committed_cents=sum(item.committed_cents for item in published),
            published_count=len(published),
            in_funding_count=sum(
                item.funding_status == FundingStatus.IN_FUNDING for item in published
            ),
            pending_review_count=sum(
                item.funding_status == FundingStatus.PENDING_REVIEW for item in opportunities
            ),
        ),
        opportunities=opportunities,
    )


@me_router.get("/{opportunity_id}", response_model=PromoterOpportunityEditRead)
def get_my_opportunity(
    opportunity_id: int,
    current_user: CurrentUser,
    db: DbSession,
    response: Response,
) -> PromoterOpportunityEditRead:
    """Dades actuals d'una oportunitat pròpia per omplir el formulari d'edició.

    Inclou les pendents de revisió, que no tenen detall públic. La d'una altra
    entitat no existeix per a qui consulta.
    """
    response.headers["Cache-Control"] = "no-store"
    ensure_promoter(db, current_user.id)
    opportunity = db.get(Opportunity, opportunity_id)
    if opportunity is None or opportunity.user_id != current_user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, OPPORTUNITY_NOT_FOUND)
    return to_edit_read(db, opportunity)


@router.put("/{opportunity_id}/saved", status_code=status.HTTP_204_NO_CONTENT)
def save_opportunity(opportunity_id: int, current_user: CurrentUser, db: DbSession) -> Response:
    """Guarda una oportunitat publicada sense duplicar-la, també amb peticions simultànies."""
    opportunity = db.scalar(select(Opportunity).where(
        Opportunity.id == opportunity_id,
    ).with_for_update())
    if opportunity is None or not can_save_opportunity(opportunity.status):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Opportunity not available")
    try:
        db.execute(insert(SavedOpportunity).values(
            user_id=current_user.id, opportunity_id=opportunity_id,
        ).on_conflict_do_nothing())
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "Opportunity could not be saved") from None
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete("/{opportunity_id}/saved", status_code=status.HTTP_204_NO_CONTENT)
def unsave_opportunity(opportunity_id: int, current_user: CurrentUser, db: DbSession) -> Response:
    """Elimina només la relació del compte autenticat; repetir-ho no té efectes."""
    try:
        db.execute(delete(SavedOpportunity).where(
            SavedOpportunity.user_id == current_user.id,
            SavedOpportunity.opportunity_id == opportunity_id,
        ))
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "Opportunity could not be removed") from None
    return Response(status_code=status.HTTP_204_NO_CONTENT)
