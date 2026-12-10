"""Unificar migracions de cancel·lació i dev

Revision ID: 9161fe712f8a
Revises: 7938302bf546, 8e4167891efa
Create Date: 2026-12-10 11:34:10.390308
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '9161fe712f8a'
down_revision: Union[str, Sequence[str], None] = ('7938302bf546', '8e4167891efa')
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
