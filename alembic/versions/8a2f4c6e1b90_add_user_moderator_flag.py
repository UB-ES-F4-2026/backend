"""Add user moderator flag

Revision ID: 8a2f4c6e1b90
Revises: d032114e0c6f
Create Date: 2026-12-07 20:05:00.000000
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '8a2f4c6e1b90'
down_revision: Union[str, Sequence[str], None] = 'd032114e0c6f'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Cap usuari existent és moderador: es concedeix amb `python -m app.moderators`.
    op.add_column('users', sa.Column('is_moderator', sa.Boolean(), server_default='false', nullable=False))


def downgrade() -> None:
    op.drop_column('users', 'is_moderator')
