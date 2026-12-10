"""Unificar migracions de moderacio i dev

Revision ID: 7938302bf546
Revises: 9d02671c9468, b3daca46c362
Create Date: 2026-12-08 23:22:21.975711
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '7938302bf546'
down_revision: Union[str, Sequence[str], None] = ('9d02671c9468', 'b3daca46c362')
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
