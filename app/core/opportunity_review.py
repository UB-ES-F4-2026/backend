"""Revisió de les oportunitats pendents (US07.1): la transacció i el commit són de la ruta."""
from datetime import UTC, datetime
from enum import Enum

from sqlalchemy.orm import Session

from app.core.commitments import lock_opportunity, retire_commitments_by_user
from app.core.funding import FundingStatus, funding_status
from app.models.opportunity import Opportunity, OpportunityStatus


class ReviewDecision(str, Enum):
    APPROVE = "approve"
    REJECT = "reject"


class ReviewConflictCode(str, Enum):
    # Ja s'ha aprovat, rebutjat o cancel·lat.
    NOT_PENDING = "not_pending"
    # El promotor l'ha editada després que el moderador en consultés la versió.
    OPPORTUNITY_CHANGED = "opportunity_changed"
    # Només en aprovar: publicar-la la deixaria directament amb el termini finalitzat.
    DEADLINE_PASSED = "deadline_passed"


class ReviewConflict(Exception):
    """La decisió no es pot registrar; no s'ha modificat res i la ruta fa rollback."""

    def __init__(self, code: ReviewConflictCode) -> None:
        super().__init__(code.value)
        self.code = code


def review_conflict(
    opportunity: Opportunity, decision: ReviewDecision, version: int, now: datetime
) -> ReviewConflictCode | None:
    """Per què no es pot registrar la decisió; `None` si es pot.

    L'ordre és la prioritat entre conflictes. Una oportunitat que ja no és
    pendent no admet cap decisió, hagi canviat o no. Si ha canviat, el moderador
    ha de revisar les dades noves abans de cap altra comprovació: el promotor pot
    haver allargat el termini. Pendent és el mateix que compta el panell
    (`FundingStatus.PENDING_REVIEW`), i el termini venç a `deadline <= now`, com
    a `funding_status`.
    """
    if funding_status(opportunity, now) != FundingStatus.PENDING_REVIEW:
        return ReviewConflictCode.NOT_PENDING
    if opportunity.version != version:
        return ReviewConflictCode.OPPORTUNITY_CHANGED
    if decision is ReviewDecision.APPROVE and opportunity.deadline <= now:
        return ReviewConflictCode.DEADLINE_PASSED
    return None


def review_opportunity(
    db: Session,
    *,
    opportunity_id: int,
    moderator_id: int,
    decision: ReviewDecision,
    version: int,
) -> Opportunity:
    """Aprova o rebutja una oportunitat pendent dins la transacció de qui la crida.

    Bloqueja l'oportunitat abans de comprovar-la. L'edició i la cancel·lació del
    promotor, i una altra decisió simultània, també la bloquegen primer: o bé
    arriben abans (i aquesta decisió en veu el resultat) o bé esperen i la troben
    ja resolta. Així es conserva la primera decisió.

    Aprovar la publica: l'aportació inicial continua reservada i comptada una
    sola vegada. Rebutjar retorna al saldo disponible del promotor els seus
    compromisos vigents, inclosa l'aportació inicial, amb el mateix ordre de
    bloqueig que la cancel·lació de la US06.2 (oportunitat, wallet i
    compromisos). Una segona decisió ja no la troba pendent i no abona res.

    Llança `OpportunityNotFound`, `ReviewConflict` o `WalletNotFound` (hi ha
    imports per retornar però el promotor no té wallet) sense haver modificat res.
    """
    opportunity = lock_opportunity(db, opportunity_id)
    # L'hora es pren amb el bloqueig ja obtingut: una espera no la pot desfasar.
    now = datetime.now(UTC)
    code = review_conflict(opportunity, decision, version, now)
    if code is not None:
        raise ReviewConflict(code)
    if decision is ReviewDecision.APPROVE:
        opportunity.status = OpportunityStatus.PUBLISHED
        opportunity.date_published = now
    else:
        retire_commitments_by_user(
            db, user_id=opportunity.user_id, opportunity=opportunity, now=now
        )
        opportunity.status = OpportunityStatus.REJECTED
    opportunity.reviewed_by_id = moderator_id
    opportunity.reviewed_at = now
    db.flush()
    return opportunity
