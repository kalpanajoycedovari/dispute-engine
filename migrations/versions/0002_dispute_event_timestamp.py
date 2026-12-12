"""Store the Stripe timestamp of the last event applied to a dispute."""

import sqlalchemy as sa
from alembic import op


revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("disputes", sa.Column("last_stripe_event_at", sa.DateTime(timezone=True)))


def downgrade() -> None:
    op.drop_column("disputes", "last_stripe_event_at")
