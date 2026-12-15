"""Afegir data de compleció d’adquisicions

Revision ID: 6f285a8c33c6
Revises: 8a2f4c6e1b90
Create Date: 2026-12-07 19:21:34.809557
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '6f285a8c33c6'
down_revision: Union[str, Sequence[str], None] = '8a2f4c6e1b90'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('opportunities', sa.Column('acquisition_completed_at', sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column('opportunities', 'acquisition_completed_at')
