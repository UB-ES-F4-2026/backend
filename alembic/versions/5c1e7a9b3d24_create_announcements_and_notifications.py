"""Create announcements and notifications

Revision ID: 5c1e7a9b3d24
Revises: d032114e0c6f
Create Date: 2026-12-07 18:10:00.000000
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '5c1e7a9b3d24'
down_revision: Union[str, Sequence[str], None] = 'd032114e0c6f'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'opportunity_announcements',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('opportunity_id', sa.Integer(), nullable=False),
        sa.Column('title', sa.String(length=150), nullable=False),
        sa.Column('message', sa.Text(), nullable=False),
        sa.Column('published_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.CheckConstraint(r"message ~ '\S'", name=op.f('ck_opportunity_announcements_message_not_blank')),
        sa.CheckConstraint(r"title ~ '\S'", name=op.f('ck_opportunity_announcements_title_not_blank')),
        sa.ForeignKeyConstraint(['opportunity_id'], ['opportunities.id'], name=op.f('fk_opportunity_announcements_opportunity_id_opportunities'), ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_opportunity_announcements')),
    )
    op.create_index(op.f('ix_opportunity_announcements_opportunity_id'), 'opportunity_announcements', ['opportunity_id'], unique=False)
    op.create_index(op.f('ix_opportunity_announcements_published_at'), 'opportunity_announcements', ['published_at'], unique=False)
    op.create_table(
        'notifications',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=False),
        sa.Column('announcement_id', sa.Integer(), nullable=False),
        sa.Column('read_at', sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(['announcement_id'], ['opportunity_announcements.id'], name=op.f('fk_notifications_announcement_id_opportunity_announcements'), ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_notifications_user_id_users'), ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_notifications')),
        sa.UniqueConstraint('user_id', 'announcement_id', name='uq_notifications_user_id_announcement_id'),
    )
    op.create_index(op.f('ix_notifications_announcement_id'), 'notifications', ['announcement_id'], unique=False)


def downgrade() -> None:
    op.drop_index(op.f('ix_notifications_announcement_id'), table_name='notifications')
    op.drop_table('notifications')
    op.drop_index(op.f('ix_opportunity_announcements_published_at'), table_name='opportunity_announcements')
    op.drop_index(op.f('ix_opportunity_announcements_opportunity_id'), table_name='opportunity_announcements')
    op.drop_table('opportunity_announcements')
