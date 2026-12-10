"""Add cancelled opportunity status

Revision ID: 8e4167891efa
Revises: d032114e0c6f
Create Date: 2026-12-09 10:00:00.000000

Escrita a mà: autogenerate no detecta valors nous d'un enum natiu.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '8e4167891efa'
down_revision: Union[str, Sequence[str], None] = 'd032114e0c6f'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# CHECK que comparen `status` amb valors de l'enum: depenen del tipus.
STATUS_CHECKS = {
    'ck_opportunities_public_status_requires_date_published':
        "status NOT IN ('published', 'closed') OR date_published IS NOT NULL",
    'ck_opportunities_closed_status_matches_date_closed':
        "(status = 'closed') = (date_closed IS NOT NULL)",
}


def upgrade() -> None:
    # PostgreSQL permet afegir el valor dins la transacció de la migració,
    # sempre que aquesta mateixa transacció no l'utilitzi.
    op.execute("ALTER TYPE opportunity_status ADD VALUE IF NOT EXISTS 'cancelled'")


def downgrade() -> None:
    if op.get_bind().scalar(
        sa.text("SELECT 1 FROM opportunities WHERE status = 'cancelled' LIMIT 1")
    ) is not None:
        raise RuntimeError(
            "No es pot fer downgrade: Encara hi ha oportunitats amb estat 'cancelled'."
        )
        
    # Una cancel·lada no té equivalent anterior; com que ja no és pública ni
    # admet inversions, la més propera és una de rebutjada.
    op.execute("UPDATE opportunities SET status = 'rejected' WHERE status = 'cancelled'")
    # PostgreSQL no permet treure un valor d'un enum: es recrea el tipus sense
    # ell, com a la migració 0009, i amb ell els CHECK que en depenen.
    for name in STATUS_CHECKS:
        op.drop_constraint(op.f(name), 'opportunities', type_='check')
    op.execute("ALTER TYPE opportunity_status RENAME TO opportunity_status_old")
    op.execute(
        "CREATE TYPE opportunity_status AS ENUM ('draft', 'published', 'rejected', 'closed')"
    )
    op.execute("ALTER TABLE opportunities ALTER COLUMN status DROP DEFAULT")
    op.execute(
        "ALTER TABLE opportunities ALTER COLUMN status TYPE opportunity_status "
        "USING status::text::opportunity_status"
    )
    op.execute("ALTER TABLE opportunities ALTER COLUMN status SET DEFAULT 'published'")
    op.execute("DROP TYPE opportunity_status_old")
    for name, condition in STATUS_CHECKS.items():
        op.create_check_constraint(op.f(name), 'opportunities', condition)
