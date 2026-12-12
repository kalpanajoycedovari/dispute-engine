"""Record draft evidence references and grounding results."""

import sqlalchemy as sa
from alembic import op


revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("response_drafts", sa.Column("evidence_item_ids", sa.JSON(), server_default="[]", nullable=False))
    op.add_column("response_drafts", sa.Column("grounding_passed", sa.Boolean()))
    op.add_column("response_drafts", sa.Column("grounding_failures", sa.JSON(), server_default="[]", nullable=False))
    op.create_check_constraint(
        "ck_response_drafts_failed_grounding_unapproved",
        "response_drafts",
        "grounding_passed IS DISTINCT FROM FALSE OR (approved_by IS NULL AND approved_at IS NULL)",
    )


def downgrade() -> None:
    op.drop_constraint("ck_response_drafts_failed_grounding_unapproved", "response_drafts", type_="check")
    op.drop_column("response_drafts", "grounding_failures")
    op.drop_column("response_drafts", "grounding_passed")
    op.drop_column("response_drafts", "evidence_item_ids")
