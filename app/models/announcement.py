"""Novetats que una entitat promotora publica sobre una de les seves oportunitats."""
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base

TITLE_MAX_LENGTH = 150
MESSAGE_MAX_LENGTH = 5000


class Announcement(Base):
    """Una novetat és un missatge informatiu: publicar-la no canvia l'oportunitat.

    No és pública. Només la reben els inversors que l'oportunitat té en el moment
    de publicar-la, cadascun amb la seva `Notification`. És informació, no un
    registre financer, i per això s'esborra en cascada amb l'oportunitat.
    """

    __tablename__ = "opportunity_announcements"
    __table_args__ = (
        # Almenys un caràcter que no sigui espai, tabulador ni salt de línia.
        CheckConstraint(r"title ~ '\S'", name="title_not_blank"),
        CheckConstraint(r"message ~ '\S'", name="message_not_blank"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    opportunity_id: Mapped[int] = mapped_column(
        ForeignKey("opportunities.id", ondelete="CASCADE"), index=True
    )
    title: Mapped[str] = mapped_column(String(TITLE_MAX_LENGTH))
    message: Mapped[str] = mapped_column(Text)
    # Les notificacions es llisten de la més recent a la més antiga.
    published_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), index=True
    )
