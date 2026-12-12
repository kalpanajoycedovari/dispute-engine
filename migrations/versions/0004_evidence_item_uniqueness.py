"""Enforce one evidence item per dispute field and store the order carrier."""

import sqlalchemy as sa
from alembic import op


revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("orders", sa.Column("carrier", sa.String()))
    op.create_unique_constraint("uq_evidence_items_dispute_kind", "evidence_items", ["dispute_id", "kind"])


def downgrade() -> None:
    op.drop_constraint("uq_evidence_items_dispute_kind", "evidence_items", type_="unique")
    op.drop_column("orders", "carrier")
