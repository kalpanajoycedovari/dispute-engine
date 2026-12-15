"""Record submission attempts, audit events and Stripe dispute outcomes."""

import sqlalchemy as sa
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("disputes", sa.Column("outcome", sa.String()))
    op.add_column("submissions", sa.Column("created_at", sa.DateTime(timezone=True),
                                           server_default=sa.func.now(), nullable=False))
    op.add_column("submissions", sa.Column("payload_hash", sa.String(64)))
    op.add_column("submissions", sa.Column("error_code", sa.String(80)))
    op.create_table(
        "audit_log",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("merchant_id", sa.BigInteger(), sa.ForeignKey("merchants.id"), nullable=False),
        sa.Column("reviewer_id", sa.BigInteger(), nullable=False),
        sa.Column("draft_id", sa.BigInteger(), nullable=False),
        sa.Column("action", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["merchant_id", "reviewer_id"], ["reviewers.merchant_id", "reviewers.id"],
                                name="fk_audit_log_merchant_reviewer"),
        sa.ForeignKeyConstraint(["merchant_id", "draft_id"], ["response_drafts.merchant_id", "response_drafts.id"],
                                name="fk_audit_log_merchant_draft"),
    )


def downgrade() -> None:
    op.drop_table("audit_log")
    op.drop_column("submissions", "error_code")
    op.drop_column("submissions", "payload_hash")
    op.drop_column("submissions", "created_at")
    op.drop_column("disputes", "outcome")
