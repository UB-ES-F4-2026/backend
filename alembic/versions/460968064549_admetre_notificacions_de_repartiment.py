"""Admetre notificacions de repartiment

Revision ID: 460968064549
Revises: 53b688b51b43
Create Date: 2026-12-13 17:17:30.329314
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '460968064549'
down_revision: Union[str, Sequence[str], None] = '53b688b51b43'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('notifications', sa.Column('distribution_id', sa.Integer(), nullable=True))
    op.alter_column('notifications', 'announcement_id',
               existing_type=sa.INTEGER(),
               nullable=True)
    op.create_index(op.f('ix_notifications_distribution_id'), 'notifications', ['distribution_id'], unique=False)
    op.create_unique_constraint('uq_notifications_user_id_distribution_id', 'notifications', ['user_id', 'distribution_id'])
    op.create_foreign_key(op.f('fk_notifications_distribution_id_distributions'), 'notifications', 'distributions', ['distribution_id'], ['id'], ondelete='CASCADE')
    # Alembic no detecta les restriccions CHECK: s'afegeix a mà.
    op.create_check_constraint(
        op.f('ck_notifications_single_source'), 'notifications',
        'num_nonnulls(announcement_id, distribution_id) = 1',
    )


def downgrade() -> None:
    # L'esquema anterior no pot representar els avisos de repartiment; les novetats es
    # conserven, i els repartiments i els imports abonats també.
    op.execute("DELETE FROM notifications WHERE distribution_id IS NOT NULL")
    op.drop_constraint(op.f('ck_notifications_single_source'), 'notifications', type_='check')
    op.drop_constraint(op.f('fk_notifications_distribution_id_distributions'), 'notifications', type_='foreignkey')
    op.drop_constraint('uq_notifications_user_id_distribution_id', 'notifications', type_='unique')
    op.drop_index(op.f('ix_notifications_distribution_id'), table_name='notifications')
    op.alter_column('notifications', 'announcement_id',
               existing_type=sa.INTEGER(),
               nullable=False)
    op.drop_column('notifications', 'distribution_id')
