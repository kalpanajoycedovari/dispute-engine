"""Rename the order carrier column to shipping_carrier."""

from alembic import op


revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column("orders", "carrier", new_column_name="shipping_carrier")


def downgrade() -> None:
    op.alter_column("orders", "shipping_carrier", new_column_name="carrier")
