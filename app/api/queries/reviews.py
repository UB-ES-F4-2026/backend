"""Projecció de les oportunitats pendents de revisió segons la regla compartida de moderació."""

from sqlalchemy import Select, select

from app.core.moderation import pending_review
from app.models.opportunity import Opportunity
from app.models.promoting_entity import PromotingEntity


def pending_reviews_statement() -> Select:
    """Projecta només les dades de la llista, sense carregar galeries ni fitxes.

    Les mateixes oportunitats que compta «Pendientes de revisión» al panell,
    tinguin el termini que tinguin. Primer les que fa més temps que esperen.
    """
    return (
        select(
            Opportunity.id,
            Opportunity.title,
            Opportunity.type,
            PromotingEntity.legal_name.label("promoter_legal_name"),
            Opportunity.version,
        )
        .join(Opportunity.promoter)
        .where(pending_review())
        .order_by(Opportunity.created_at, Opportunity.id)
    )
