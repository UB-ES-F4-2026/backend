"""Notificacions de l'usuari autenticat: novetats i repartiments de les seves inversions."""
from datetime import UTC, datetime

from fastapi import APIRouter, HTTPException, Response, status
from sqlalchemy import and_, func, select, update

from app.api.deps import CurrentUser, DbSession
from app.core.announcements import message_preview
from app.models.announcement import Announcement
from app.models.distribution import Distribution, DistributionShare
from app.models.notification import Notification
from app.models.opportunity import Opportunity
from app.schemas.notification import (
    NotificationDetailRead,
    NotificationRead,
    NotificationsRead,
    NotificationType,
)

router = APIRouter(prefix="/api/me/notifications", tags=["notifications"])

NOTIFICATION_NOT_FOUND = "Notification not found"

# Cada notificació amb la seva novetat o el seu repartiment i el nom de l'oportunitat.
# Ni les novetats ni els repartiments són públics: l'usuari hi arriba només per les
# seves pròpies notificacions, i d'un repartiment només en veu la seva part.
occurred_at = func.coalesce(Announcement.published_at, Distribution.created_at)
received_notifications = (
    select(
        Notification,
        Announcement,
        DistributionShare.amount_cents,
        Opportunity.id,
        Opportunity.title,
        occurred_at,
    )
    .outerjoin(Announcement, Announcement.id == Notification.announcement_id)
    .outerjoin(Distribution, Distribution.id == Notification.distribution_id)
    .outerjoin(
        DistributionShare,
        and_(
            DistributionShare.distribution_id == Notification.distribution_id,
            DistributionShare.user_id == Notification.user_id,
        ),
    )
    .join(
        Opportunity,
        Opportunity.id == func.coalesce(Announcement.opportunity_id, Distribution.opportunity_id),
    )
)


def notification_type(notification: Notification) -> NotificationType:
    if notification.distribution_id is not None:
        return NotificationType.DISTRIBUTION
    return NotificationType.ANNOUNCEMENT


@router.get("", response_model=NotificationsRead)
def get_my_notifications(
    current_user: CurrentUser,
    db: DbSession,
    response: Response,
) -> NotificationsRead:
    """Notificacions de l'usuari autenticat, de la més recent a la més antiga.

    Les llegides continuen a la llista, al lloc que els toca per data. Consultar
    la llista no en marca cap com a llegida.
    """
    response.headers["Cache-Control"] = "no-store"
    rows = db.execute(
        received_notifications
        .where(Notification.user_id == current_user.id)
        .order_by(occurred_at.desc(), Notification.id.desc())
    ).all()
    notifications = [
        NotificationRead(
            id=notification.id,
            type=notification_type(notification),
            opportunity_id=opportunity_id,
            opportunity_title=opportunity_title,
            title=announcement.title if announcement else None,
            preview=message_preview(announcement.message) if announcement else None,
            amount_cents=amount_cents,
            published_at=published_at,
            is_read=notification.read_at is not None,
        )
        for (
            notification, announcement, amount_cents, opportunity_id, opportunity_title, published_at
        ) in rows
    ]
    return NotificationsRead(
        unread_count=sum(not item.is_read for item in notifications),
        notifications=notifications,
    )


@router.get("/{notification_id}", response_model=NotificationDetailRead)
def read_my_notification(
    notification_id: int,
    current_user: CurrentUser,
    db: DbSession,
    response: Response,
) -> NotificationDetailRead:
    """Retorna la novetat completa o l'import rebut i deixa la notificació llegida.

    És idempotent: només la primera consulta desa el moment de lectura, i la
    notificació es pot tornar a obrir tantes vegades com calgui.
    """
    response.headers["Cache-Control"] = "no-store"
    row = db.execute(
        received_notifications.where(
            Notification.id == notification_id,
            # La notificació d'un altre usuari tampoc existeix.
            Notification.user_id == current_user.id,
        )
    ).one_or_none()
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, NOTIFICATION_NOT_FOUND)

    notification, announcement, amount_cents, opportunity_id, opportunity_title, published_at = row
    result = NotificationDetailRead(
        id=notification.id,
        type=notification_type(notification),
        opportunity_id=opportunity_id,
        opportunity_title=opportunity_title,
        title=announcement.title if announcement else None,
        message=announcement.message if announcement else None,
        amount_cents=amount_cents,
        published_at=published_at,
        is_read=True,
    )
    # La condició evita que dues consultes simultànies sobreescriguin la primera lectura.
    db.execute(
        update(Notification)
        .where(Notification.id == notification.id, Notification.read_at.is_(None))
        .values(read_at=datetime.now(UTC))
    )
    db.commit()
    return result
