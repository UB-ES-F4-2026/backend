"""Registered users who can log in to the API."""
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import Boolean, DateTime, String, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base

if TYPE_CHECKING:
    from app.models.promoting_entity import PromotingEntity
    from app.models.wallet import Wallet


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(320), unique=True)
    first_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    last_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    phone: Mapped[str | None] = mapped_column(String(20), nullable=True)
    hashed_password: Mapped[str] = mapped_column(String(60))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    # Cap ruta de l'API la modifica: es concedeix amb `python -m app.moderators`.
    is_moderator: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false"
    )
    wallet: Mapped["Wallet"] = relationship(
        back_populates="user", cascade="all, delete-orphan", single_parent=True
    )
    promoting_entity: Mapped["PromotingEntity | None"] = relationship(
        back_populates="user",
        cascade="all, delete-orphan",
        single_parent=True,
        uselist=False,
    )

    @property
    def is_promoter(self) -> bool:
        return self.promoting_entity is not None
