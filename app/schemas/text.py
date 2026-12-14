"""Tipus de text compartits pels esquemes d'entrada."""
from typing import Annotated

from pydantic import AfterValidator


def reject_null_characters(value: str) -> str:
    if "\0" in value:
        raise ValueError("Null characters are not allowed")
    return value


# PostgreSQL no admet el caràcter NUL: sense aquesta comprovació, desar-lo acaba en un 500.
# En un `Annotated` amb `StringConstraints`, va després: si va abans, `strip_whitespace`
# s'aplica més tard que la longitud mínima i s'accepta un text en blanc.
NoNullCharacters = AfterValidator(reject_null_characters)

# Text que es desa a la base de dades.
StorableText = Annotated[str, NoNullCharacters]
