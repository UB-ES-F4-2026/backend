"""Respostes de les notificacions de l'usuari autenticat."""
from datetime import datetime

from pydantic import BaseModel


class NotificationRead(BaseModel):
    """Una novetat rebuda, tal com es mostra a la llista de «Notificaciones»."""

    id: int
    opportunity_id: int
    opportunity_title: str
    title: str
    # Inici del missatge en una sola línia; el missatge sencer és al detall.
    preview: str
    published_at: datetime
    is_read: bool


class NotificationsRead(BaseModel):
    """Notificacions de l'usuari, de la més recent a la més antiga."""

    # Notificacions de la llista que encara no s'han obert.
    unread_count: int
    notifications: list[NotificationRead]


class NotificationDetailRead(BaseModel):
    """La novetat completa. Consultar-la la deixa llegida, així que `is_read` és cert."""

    id: int
    opportunity_id: int
    opportunity_title: str
    title: str
    message: str
    published_at: datetime
    is_read: bool
