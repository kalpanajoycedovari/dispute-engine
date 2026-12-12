"""Add synthetic order product and tracking details."""

import sqlalchemy as sa
from alembic import op


revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("orders", sa.Column("product_description", sa.Text()))
    op.add_column("orders", sa.Column("tracking_number", sa.String()))


def downgrade() -> None:
    op.drop_column("orders", "tracking_number")
    op.drop_column("orders", "product_description")
