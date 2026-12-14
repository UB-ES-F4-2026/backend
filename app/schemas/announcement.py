"""Cossos de petició i resposta de les novetats d'una oportunitat."""
from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, StringConstraints

from app.models.announcement import MESSAGE_MAX_LENGTH, TITLE_MAX_LENGTH
from app.schemas.text import NoNullCharacters

# Els espais dels extrems es treuen abans de comprovar la longitud: un text
# només amb espais queda buit i es rebutja.
AnnouncementTitle = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=TITLE_MAX_LENGTH),
    NoNullCharacters,
]
AnnouncementMessage = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=MESSAGE_MAX_LENGTH),
    NoNullCharacters,
]


class AnnouncementCreate(BaseModel):
    title: AnnouncementTitle
    message: AnnouncementMessage


class AnnouncementRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    opportunity_id: int
    title: str
    message: str
    published_at: datetime
