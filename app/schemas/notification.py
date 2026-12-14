"""Respostes de les notificacions de l'usuari autenticat."""
from datetime import datetime
from enum import Enum

from pydantic import BaseModel


class NotificationType(str, Enum):
    ANNOUNCEMENT = "announcement"
    DISTRIBUTION = "distribution"


class NotificationRead(BaseModel):
    """Una notificació rebuda, tal com es mostra a la llista de «Notificaciones».

    `title` i `preview` només en tenen les novetats, i `amount_cents` només els
    repartiments: el text d'un repartiment el redacta el frontend.
    """

    id: int
    type: NotificationType
    opportunity_id: int
    opportunity_title: str
    title: str | None
    # Inici del missatge en una sola línia; el missatge sencer és al detall.
    preview: str | None
    # Import que ha rebut l'usuari; mai el total repartit ni el d'altres inversors.
    amount_cents: int | None
    published_at: datetime
    is_read: bool


class NotificationsRead(BaseModel):
    """Notificacions de l'usuari, de la més recent a la més antiga."""

    # Notificacions de la llista que encara no s'han obert.
    unread_count: int
    notifications: list[NotificationRead]


class NotificationDetailRead(BaseModel):
    """La notificació completa. Consultar-la la deixa llegida, així que `is_read` és cert.

    Com a la llista, `title` i `message` són nuls en un repartiment i
    `amount_cents` ho és en una novetat.
    """

    id: int
    type: NotificationType
    opportunity_id: int
    opportunity_title: str
    title: str | None
    message: str | None
    # Import que ha rebut l'usuari; mai el total repartit ni el d'altres inversors.
    amount_cents: int | None
    published_at: datetime
    is_read: bool
