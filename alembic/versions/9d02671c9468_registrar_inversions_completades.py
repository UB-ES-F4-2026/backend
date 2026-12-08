"""Registrar inversions completades

Revision ID: 9d02671c9468
Revises: 6f285a8c33c6
Create Date: 2026-12-08 19:16:34.755989
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '9d02671c9468'
down_revision: Union[str, Sequence[str], None] = '6f285a8c33c6'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('commitments', sa.Column('completed_at', sa.DateTime(timezone=True), nullable=True))
    op.create_check_constraint(op.f('ck_commitments_retired_or_completed'), 'commitments', 'retired_at IS NULL OR completed_at IS NULL')


def downgrade() -> None:
    # Manté estable el resultat fins que s'hagi eliminat la columna.
    op.execute("LOCK TABLE commitments IN ACCESS EXCLUSIVE MODE")
    completed = op.get_bind().scalar(sa.text(
        "SELECT EXISTS (SELECT 1 FROM commitments WHERE completed_at IS NOT NULL)"
    ))
    if completed:
        raise RuntimeError("Cannot downgrade while completed investments exist")
    op.drop_constraint(op.f('ck_commitments_retired_or_completed'), 'commitments', type_='check')
    op.drop_column('commitments', 'completed_at')
