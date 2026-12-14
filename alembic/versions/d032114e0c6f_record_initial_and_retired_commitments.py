"""Record initial and retired commitments

Revision ID: d032114e0c6f
Revises: 24ca1e48a929
Create Date: 2026-12-03 14:27:39.816982
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'd032114e0c6f'
down_revision: Union[str, Sequence[str], None] = '24ca1e48a929'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('commitments', sa.Column('is_initial', sa.Boolean(), server_default='false', nullable=False))
    op.add_column('commitments', sa.Column('retired_at', sa.DateTime(timezone=True), nullable=True))
    # L'aportació inicial es crea a la mateixa transacció que l'oportunitat, i
    # `now()` de PostgreSQL és l'inici de la transacció: totes dues tenen el
    # mateix `created_at`. Cap altre compromís de l'entitat promotora el pot
    # tenir, perquè les aportacions posteriors requereixen que estigui publicada.
    op.execute(
        """
        UPDATE commitments AS c
        SET is_initial = true
        FROM opportunities AS o
        WHERE c.opportunity_id = o.id
          AND c.user_id = o.user_id
          AND c.created_at = o.created_at
        """
    )


def downgrade() -> None:
    # Sense `retired_at`, un compromís retirat tornaria a semblar vigent tot i que
    # el seu import ja és al saldo disponible. No s'esborren registres financers
    # en silenci: cal resoldre'ls abans de desfer la migració.
    retired = op.get_bind().scalar(
        sa.text("SELECT count(*) FROM commitments WHERE retired_at IS NOT NULL")
    )
    if retired:
        raise RuntimeError(
            f"Cannot downgrade: {retired} retired commitments would become active again"
        )
    op.drop_column('commitments', 'retired_at')
    op.drop_column('commitments', 'is_initial')
