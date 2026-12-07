"""Notificacions de l'usuari autenticat: les novetats de les oportunitats on ha invertit."""
from datetime import UTC, datetime

from fastapi import APIRouter, HTTPException, Response, status
from sqlalchemy import select, update

from app.api.deps import CurrentUser, DbSession
from app.core.announcements import message_preview
from app.models.announcement import Announcement
from app.models.notification import Notification
from app.models.opportunity import Opportunity
from app.schemas.notification import (
    NotificationDetailRead,
    NotificationRead,
    NotificationsRead,
)

router = APIRouter(prefix="/api/me/notifications", tags=["notifications"])

NOTIFICATION_NOT_FOUND = "Notification not found"

# Cada notificació amb la seva novetat i el nom de l'oportunitat. Una novetat no
# és pública: l'usuari hi arriba només per les seves pròpies notificacions.
received_announcements = (
    select(Notification, Announcement, Opportunity.title)
    .join(Announcement, Announcement.id == Notification.announcement_id)
    .join(Opportunity, Opportunity.id == Announcement.opportunity_id)
)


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
        received_announcements
        .where(Notification.user_id == current_user.id)
        .order_by(Announcement.published_at.desc(), Announcement.id.desc())
    ).all()
    notifications = [
        NotificationRead(
            id=notification.id,
            opportunity_id=announcement.opportunity_id,
            opportunity_title=opportunity_title,
            title=announcement.title,
            preview=message_preview(announcement.message),
            published_at=announcement.published_at,
            is_read=notification.read_at is not None,
        )
        for notification, announcement, opportunity_title in rows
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
    """Retorna la novetat completa i deixa la notificació llegida.

    És idempotent: només la primera consulta desa el moment de lectura, i la
    notificació es pot tornar a obrir tantes vegades com calgui.
    """
    response.headers["Cache-Control"] = "no-store"
    row = db.execute(
        received_announcements.where(
            Notification.id == notification_id,
            # La notificació d'un altre usuari tampoc existeix.
            Notification.user_id == current_user.id,
        )
    ).one_or_none()
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, NOTIFICATION_NOT_FOUND)

    notification, announcement, opportunity_title = row
    result = NotificationDetailRead(
        id=notification.id,
        opportunity_id=announcement.opportunity_id,
        opportunity_title=opportunity_title,
        title=announcement.title,
        message=announcement.message,
        published_at=announcement.published_at,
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
