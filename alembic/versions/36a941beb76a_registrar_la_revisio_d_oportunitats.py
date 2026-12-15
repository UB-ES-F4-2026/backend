"""Registrar la revisió d'oportunitats

Revision ID: 36a941beb76a
Revises: 460968064549
Create Date: 2026-12-14 10:00:00.000000

US07.1: versió de la proposta i decisió del moderador. L'estat `rejected` ja
existeix a l'enum `opportunity_status`.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '36a941beb76a'
down_revision: Union[str, Sequence[str], None] = '460968064549'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Les oportunitats existents comencen a la versió 1, com les noves.
    op.add_column(
        'opportunities',
        sa.Column('version', sa.Integer(), server_default='1', nullable=False),
    )
    op.add_column('opportunities', sa.Column('reviewed_by_id', sa.Integer(), nullable=True))
    op.add_column(
        'opportunities',
        sa.Column('reviewed_at', sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        op.f('ix_opportunities_reviewed_by_id'), 'opportunities', ['reviewed_by_id'], unique=False
    )
    op.create_foreign_key(
        op.f('fk_opportunities_reviewed_by_id_users'), 'opportunities', 'users',
        ['reviewed_by_id'], ['id'], ondelete='SET NULL',
    )
    # Alembic no detecta les restriccions CHECK: s'afegeixen a mà.
    op.create_check_constraint(op.f('ck_opportunities_version_positive'), 'opportunities', 'version >= 1')
    op.create_check_constraint(
        op.f('ck_opportunities_reviewer_requires_reviewed_at'), 'opportunities',
        'reviewed_by_id IS NULL OR reviewed_at IS NOT NULL',
    )


def downgrade() -> None:
    # Els estats es conserven: només es perd la versió i qui va decidir la revisió.
    op.drop_constraint(
        op.f('ck_opportunities_reviewer_requires_reviewed_at'), 'opportunities', type_='check'
    )
    op.drop_constraint(op.f('ck_opportunities_version_positive'), 'opportunities', type_='check')
    op.drop_constraint(
        op.f('fk_opportunities_reviewed_by_id_users'), 'opportunities', type_='foreignkey'
    )
    op.drop_index(op.f('ix_opportunities_reviewed_by_id'), table_name='opportunities')
    op.drop_column('opportunities', 'reviewed_at')
    op.drop_column('opportunities', 'reviewed_by_id')
    op.drop_column('opportunities', 'version')
