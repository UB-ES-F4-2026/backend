"""Publicar una novetat d'una oportunitat i notificar-ne els inversors.

Cap funció d'aquest mòdul fa `commit()`: la transacció és de qui les crida. La
novetat i les notificacions es desen juntes o no es desa res.
"""
from sqlalchemy import insert, literal, select
from sqlalchemy.orm import Session

from app.models.announcement import Announcement
from app.models.commitment import Commitment
from app.models.notification import Notification
from app.models.opportunity import Opportunity, OpportunityStatus

# Caràcters del missatge que es mostren a la llista de notificacions.
PREVIEW_LENGTH = 140


def message_preview(message: str) -> str:
    """Vista prèvia d'una sola línia; acaba en «…» si el missatge no hi cap sencer."""
    text = " ".join(message.split())
    if len(text) <= PREVIEW_LENGTH:
        return text
    return text[:PREVIEW_LENGTH].rstrip() + "…"


def accepts_announcements(opportunity: Opportunity) -> bool:
    """Una oportunitat admet novetats mentre és publicada.

    Això inclou les que estan en finançament, les finançades i les que han
    vençut. Les pendents de revisió, les rebutjades i les tancades no n'admeten.
    Tenir o no inversors no hi influeix: sense inversors, la novetat es desa i
    no genera cap notificació.
    """
    return opportunity.status == OpportunityStatus.PUBLISHED


def notify_investors(db: Session, announcement: Announcement, opportunity: Opportunity) -> None:
    """Crea una notificació per a cada inversor actual de l'oportunitat.

    Els destinataris són els usuaris amb algun compromís vigent en aquest
    moment: qui inverteix més tard no rep les novetats anteriors, i qui retira
    el compromís després conserva les que ja tenia. `DISTINCT` en deixa una de
    sola per usuari encara que hagi fet diverses aportacions. L'entitat
    promotora no es notifica a si mateixa per la seva aportació inicial.
    """
    recipients = (
        select(Commitment.user_id, literal(announcement.id))
        .where(
            Commitment.opportunity_id == opportunity.id,
            Commitment.retired_at.is_(None),
            Commitment.user_id != opportunity.user_id,
        )
        .distinct()
    )
    db.execute(
        insert(Notification).from_select(["user_id", "announcement_id"], recipients)
    )


def publish_announcement(
    db: Session, *, opportunity: Opportunity, title: str, message: str
) -> Announcement:
    """Desa la novetat i les notificacions dels inversors a la transacció en curs.

    No modifica l'oportunitat ni la bloqueja: un compromís simultani entra o no
    entre els destinataris segons quina transacció es confirmi abans.
    """
    announcement = Announcement(opportunity_id=opportunity.id, title=title, message=message)
    db.add(announcement)
    db.flush()
    notify_investors(db, announcement, opportunity)
    return announcement
