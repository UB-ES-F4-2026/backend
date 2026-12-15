"""Crear repartiments

Revision ID: 53b688b51b43
Revises: 9161fe712f8a
Create Date: 2026-12-13 15:25:17.698805
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '53b688b51b43'
down_revision: Union[str, Sequence[str], None] = '9161fe712f8a'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table('distributions',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('opportunity_id', sa.Integer(), nullable=False),
    sa.Column('user_id', sa.Integer(), nullable=False),
    sa.Column('amount_cents', sa.BigInteger(), nullable=False),
    sa.Column('idempotency_key', sa.Uuid(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('amount_cents > 0', name=op.f('ck_distributions_amount_cents_positive')),
    sa.ForeignKeyConstraint(['opportunity_id'], ['opportunities.id'], name=op.f('fk_distributions_opportunity_id_opportunities'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_distributions_user_id_users'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_distributions')),
    sa.UniqueConstraint('opportunity_id', 'idempotency_key', name=op.f('uq_distributions_opportunity_id'))
    )
    op.create_index(op.f('ix_distributions_opportunity_id'), 'distributions', ['opportunity_id'], unique=False)
    op.create_index(op.f('ix_distributions_user_id'), 'distributions', ['user_id'], unique=False)
    op.create_table('distribution_shares',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('distribution_id', sa.Integer(), nullable=False),
    sa.Column('user_id', sa.Integer(), nullable=False),
    sa.Column('amount_cents', sa.BigInteger(), nullable=False),
    sa.CheckConstraint('amount_cents > 0', name=op.f('ck_distribution_shares_amount_cents_positive')),
    sa.ForeignKeyConstraint(['distribution_id'], ['distributions.id'], name=op.f('fk_distribution_shares_distribution_id_distributions'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_distribution_shares_user_id_users'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_distribution_shares')),
    sa.UniqueConstraint('distribution_id', 'user_id', name=op.f('uq_distribution_shares_distribution_id'))
    )
    op.create_index(op.f('ix_distribution_shares_distribution_id'), 'distribution_shares', ['distribution_id'], unique=False)
    op.create_index(op.f('ix_distribution_shares_user_id'), 'distribution_shares', ['user_id'], unique=False)


def downgrade() -> None:
    # Els saldos ja abonats no es desfan: sense els registres, no es podrien explicar.
    op.execute("LOCK TABLE distributions IN ACCESS EXCLUSIVE MODE")
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT 1 FROM distributions)")):
        raise RuntimeError("Cannot downgrade while distributions exist")
    op.drop_index(op.f('ix_distribution_shares_user_id'), table_name='distribution_shares')
    op.drop_index(op.f('ix_distribution_shares_distribution_id'), table_name='distribution_shares')
    op.drop_table('distribution_shares')
    op.drop_index(op.f('ix_distributions_user_id'), table_name='distributions')
    op.drop_index(op.f('ix_distributions_opportunity_id'), table_name='distributions')
    op.drop_table('distributions')
