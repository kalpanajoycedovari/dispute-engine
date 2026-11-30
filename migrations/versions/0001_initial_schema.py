"""initial schema

Revision ID: 0001
Revises:
Create Date: 2026-11-30 14:21:49.606287
"""
from alembic import op
import sqlalchemy as sa


revision = '0001'
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'merchants',
        sa.Column('id', sa.BigInteger(), nullable=False),
        sa.Column('stripe_account_id', sa.String(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('stripe_account_id', name='uq_merchants_stripe_account_id'),
    )
    op.create_table(
        'orders',
        sa.Column('id', sa.BigInteger(), nullable=False),
        sa.Column('merchant_id', sa.BigInteger(), nullable=False),
        sa.Column('stripe_payment_id', sa.String(), nullable=False),
        sa.Column('amount_minor', sa.BigInteger(), nullable=False),
        sa.Column('currency', sa.String(length=3), nullable=False),
        sa.Column('fulfilled_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('delivered_at', sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("currency ~ '^[A-Z]{3}$'", name='ck_orders_currency_format'),
        sa.CheckConstraint('amount_minor >= 0', name='ck_orders_amount_nonnegative'),
        sa.ForeignKeyConstraint(['merchant_id'], ['merchants.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('merchant_id', 'id', name='uq_orders_merchant_id_id'),
        sa.UniqueConstraint('merchant_id', 'stripe_payment_id', name='uq_orders_merchant_payment'),
    )
    op.create_table(
        'processed_events',
        sa.Column('merchant_id', sa.BigInteger(), nullable=False),
        sa.Column('stripe_event_id', sa.String(), nullable=False),
        sa.Column('processed_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['merchant_id'], ['merchants.id']),
        sa.PrimaryKeyConstraint('merchant_id', 'stripe_event_id'),
        sa.UniqueConstraint('stripe_event_id', name='uq_processed_events_stripe_event_id'),
    )
    op.create_table(
        'disputes',
        sa.Column('id', sa.BigInteger(), nullable=False),
        sa.Column('merchant_id', sa.BigInteger(), nullable=False),
        sa.Column('stripe_dispute_id', sa.String(), nullable=False),
        sa.Column('order_id', sa.BigInteger(), nullable=True),
        sa.Column('amount_minor', sa.BigInteger(), nullable=False),
        sa.Column('currency', sa.String(length=3), nullable=False),
        sa.Column('reason', sa.String(), nullable=False),
        sa.Column('status', sa.String(), nullable=False),
        sa.Column('response_due_at', sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("currency ~ '^[A-Z]{3}$'", name='ck_disputes_currency_format'),
        sa.CheckConstraint('amount_minor >= 0', name='ck_disputes_amount_nonnegative'),
        sa.ForeignKeyConstraint(['merchant_id', 'order_id'], ['orders.merchant_id', 'orders.id'], name='fk_disputes_merchant_order'),
        sa.ForeignKeyConstraint(['merchant_id'], ['merchants.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('merchant_id', 'id', name='uq_disputes_merchant_id_id'),
        sa.UniqueConstraint('merchant_id', 'stripe_dispute_id', name='uq_disputes_merchant_stripe_dispute'),
    )
    op.create_index('ix_disputes_merchant_response_due_at', 'disputes', ['merchant_id', 'response_due_at'], unique=False)
    op.create_index('ix_disputes_merchant_status', 'disputes', ['merchant_id', 'status'], unique=False)
    op.create_table(
        'dispute_scores',
        sa.Column('id', sa.BigInteger(), nullable=False),
        sa.Column('merchant_id', sa.BigInteger(), nullable=False),
        sa.Column('dispute_id', sa.BigInteger(), nullable=False),
        sa.Column('model_version', sa.String(), nullable=False),
        sa.Column('win_probability', sa.Float(), nullable=False),
        sa.Column('features_hash', sa.String(), nullable=False),
        sa.Column('scored_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['merchant_id', 'dispute_id'], ['disputes.merchant_id', 'disputes.id'], name='fk_dispute_scores_merchant_dispute'),
        sa.ForeignKeyConstraint(['merchant_id'], ['merchants.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_table(
        'evidence_items',
        sa.Column('id', sa.BigInteger(), nullable=False),
        sa.Column('merchant_id', sa.BigInteger(), nullable=False),
        sa.Column('dispute_id', sa.BigInteger(), nullable=False),
        sa.Column('kind', sa.String(), nullable=False),
        sa.Column('source_ref', sa.String(), nullable=False),
        sa.Column('content', sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(['merchant_id', 'dispute_id'], ['disputes.merchant_id', 'disputes.id'], name='fk_evidence_items_merchant_dispute'),
        sa.ForeignKeyConstraint(['merchant_id'], ['merchants.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_table(
        'response_drafts',
        sa.Column('id', sa.BigInteger(), nullable=False),
        sa.Column('merchant_id', sa.BigInteger(), nullable=False),
        sa.Column('dispute_id', sa.BigInteger(), nullable=False),
        sa.Column('revision', sa.Integer(), nullable=False),
        sa.Column('body', sa.Text(), nullable=False),
        sa.Column('approved_by', sa.String(), nullable=True),
        sa.Column('approved_at', sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(['merchant_id', 'dispute_id'], ['disputes.merchant_id', 'disputes.id'], name='fk_response_drafts_merchant_dispute'),
        sa.ForeignKeyConstraint(['merchant_id'], ['merchants.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('dispute_id', 'revision', name='uq_response_drafts_dispute_revision'),
        sa.UniqueConstraint('merchant_id', 'id', name='uq_response_drafts_merchant_id_id'),
    )
    op.create_table(
        'submissions',
        sa.Column('id', sa.BigInteger(), nullable=False),
        sa.Column('merchant_id', sa.BigInteger(), nullable=False),
        sa.Column('draft_id', sa.BigInteger(), nullable=False),
        sa.Column('idempotency_key', sa.String(), nullable=False),
        sa.Column('status', sa.String(), nullable=False),
        sa.Column('submitted_at', sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(['merchant_id', 'draft_id'], ['response_drafts.merchant_id', 'response_drafts.id'], name='fk_submissions_merchant_draft'),
        sa.ForeignKeyConstraint(['merchant_id'], ['merchants.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('idempotency_key', name='uq_submissions_idempotency_key'),
    )


def downgrade() -> None:
    op.drop_table('submissions')
    op.drop_table('response_drafts')
    op.drop_table('evidence_items')
    op.drop_table('dispute_scores')
    op.drop_index('ix_disputes_merchant_status', table_name='disputes')
    op.drop_index('ix_disputes_merchant_response_due_at', table_name='disputes')
    op.drop_table('disputes')
    op.drop_table('processed_events')
    op.drop_table('orders')
    op.drop_table('merchants')
