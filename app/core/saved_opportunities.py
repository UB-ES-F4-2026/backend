"""Regles comunes de les oportunitats guardades."""
from app.models.opportunity import OpportunityStatus


def can_save_opportunity(status: OpportunityStatus) -> bool:
    """El marcador depèn de la publicació, no del termini ni del capital compromès."""
    return status == OpportunityStatus.PUBLISHED
