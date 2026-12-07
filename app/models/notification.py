"""Notificacions: la còpia d'una novetat que rep cada inversor de l'oportunitat."""
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class Notification(Base):
    """Un destinatari d'una novetat, amb el seu estat de lectura.

    Hi ha com a màxim una notificació per usuari i novetat, encara que l'usuari
    hagi fet diverses aportacions a l'oportunitat. La restricció d'unicitat
    comença per `user_id`, de manera que el seu índex també serveix per filtrar
    les notificacions d'un usuari.
    """

    __tablename__ = "notifications"
    __table_args__ = (
        UniqueConstraint(
            "user_id", "announcement_id", name="uq_notifications_user_id_announcement_id"
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    announcement_id: Mapped[int] = mapped_column(
        ForeignKey("opportunity_announcements.id", ondelete="CASCADE"), index=True
    )
    # Moment de la primera lectura; nul mentre la notificació no s'ha llegit.
    read_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
