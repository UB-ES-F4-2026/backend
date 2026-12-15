"""Unir migracions de guardades i notificacions

Revision ID: b3daca46c362
Revises: 5c1e7a9b3d24, e52b3d5eadbd
Create Date: 2026-12-08 17:48:46.427292
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'b3daca46c362'
down_revision: Union[str, Sequence[str], None] = ('5c1e7a9b3d24', 'e52b3d5eadbd')
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
