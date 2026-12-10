"""Projecció de les adquisicions pendents segons la regla compartida de moderació."""

from sqlalchemy import Select, select

from app.models.opportunity import Opportunity
from app.core.moderation import pending_acquisition


def funded_acquisitions_statement() -> Select:
    """Projecta només les dades de la llista, sense carregar galeries ni promotors.

    El termini no exclou una oportunitat que ja ha assolit l'objectiu, igual
    que a `funding_status`. Les tancades, rebutjades i pendents de revisió no
    són candidates, tinguin el capital que tinguin.
    """
    return (
        select(
            Opportunity.id,
            Opportunity.title,
            Opportunity.type,
            Opportunity.target_amount_cents,
            Opportunity.committed_cents,
        )
        .where(pending_acquisition())
        .order_by(Opportunity.id)
    )
