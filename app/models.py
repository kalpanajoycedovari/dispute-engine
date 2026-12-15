from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    JSON,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    type_annotation_map = {datetime: DateTime(timezone=True)}


class Merchant(Base):
    __tablename__ = "merchants"
    __table_args__ = (UniqueConstraint("stripe_account_id", name="uq_merchants_stripe_account_id"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    stripe_account_id: Mapped[str]


class Reviewer(Base):
    __tablename__ = "reviewers"
    __table_args__ = (UniqueConstraint("merchant_id", "id", name="uq_reviewers_merchant_id_id"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    merchant_id: Mapped[int] = mapped_column(ForeignKey("merchants.id"))
    display_name: Mapped[str] = mapped_column(String(120))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class ApiKey(Base):
    __tablename__ = "api_keys"
    __table_args__ = (
        UniqueConstraint("key_prefix", name="uq_api_keys_key_prefix"),
        ForeignKeyConstraint(
            ["merchant_id", "reviewer_id"], ["reviewers.merchant_id", "reviewers.id"],
            name="fk_api_keys_merchant_reviewer",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    merchant_id: Mapped[int] = mapped_column(ForeignKey("merchants.id"))
    reviewer_id: Mapped[int] = mapped_column(BigInteger)
    key_prefix: Mapped[str] = mapped_column(String(12))
    key_hash: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    revoked_at: Mapped[datetime | None]


class ProcessedEvent(Base):
    __tablename__ = "processed_events"
    __table_args__ = (UniqueConstraint("stripe_event_id", name="uq_processed_events_stripe_event_id"),)

    merchant_id: Mapped[int] = mapped_column(ForeignKey("merchants.id"), primary_key=True)
    stripe_event_id: Mapped[str] = mapped_column(primary_key=True)
    processed_at: Mapped[datetime] = mapped_column(server_default=func.now())


class Order(Base):
    __tablename__ = "orders"
    __table_args__ = (
        UniqueConstraint("merchant_id", "id", name="uq_orders_merchant_id_id"),
        UniqueConstraint("merchant_id", "stripe_payment_id", name="uq_orders_merchant_payment"),
        CheckConstraint("amount_minor >= 0", name="ck_orders_amount_nonnegative"),
        CheckConstraint("currency ~ '^[A-Z]{3}$'", name="ck_orders_currency_format"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    merchant_id: Mapped[int] = mapped_column(ForeignKey("merchants.id"))
    stripe_payment_id: Mapped[str]
    amount_minor: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(3))
    fulfilled_at: Mapped[datetime | None]
    delivered_at: Mapped[datetime | None]
    product_description: Mapped[str | None] = mapped_column(Text)
    tracking_number: Mapped[str | None]
    shipping_carrier: Mapped[str | None]


class Dispute(Base):
    __tablename__ = "disputes"
    __table_args__ = (
        UniqueConstraint("merchant_id", "id", name="uq_disputes_merchant_id_id"),
        UniqueConstraint("merchant_id", "stripe_dispute_id", name="uq_disputes_merchant_stripe_dispute"),
        ForeignKeyConstraint(
            ["merchant_id", "order_id"], ["orders.merchant_id", "orders.id"],
            name="fk_disputes_merchant_order",
        ),
        CheckConstraint("amount_minor >= 0", name="ck_disputes_amount_nonnegative"),
        CheckConstraint("currency ~ '^[A-Z]{3}$'", name="ck_disputes_currency_format"),
        Index("ix_disputes_merchant_response_due_at", "merchant_id", "response_due_at"),
        Index("ix_disputes_merchant_status", "merchant_id", "status"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    merchant_id: Mapped[int] = mapped_column(ForeignKey("merchants.id"))
    stripe_dispute_id: Mapped[str]
    order_id: Mapped[int | None] = mapped_column(BigInteger)
    amount_minor: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(3))
    reason: Mapped[str]
    status: Mapped[str]
    response_due_at: Mapped[datetime | None]
    last_stripe_event_at: Mapped[datetime | None]
    outcome: Mapped[str | None]


class DisputeScore(Base):
    __tablename__ = "dispute_scores"
    __table_args__ = (
        ForeignKeyConstraint(
            ["merchant_id", "dispute_id"], ["disputes.merchant_id", "disputes.id"],
            name="fk_dispute_scores_merchant_dispute",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    merchant_id: Mapped[int] = mapped_column(ForeignKey("merchants.id"))
    dispute_id: Mapped[int] = mapped_column(BigInteger)
    model_version: Mapped[str]
    win_probability: Mapped[float]
    features_hash: Mapped[str]
    scored_at: Mapped[datetime] = mapped_column(server_default=func.now())


class EvidenceItem(Base):
    __tablename__ = "evidence_items"
    __table_args__ = (
        UniqueConstraint("dispute_id", "kind", name="uq_evidence_items_dispute_kind"),
        ForeignKeyConstraint(
            ["merchant_id", "dispute_id"], ["disputes.merchant_id", "disputes.id"],
            name="fk_evidence_items_merchant_dispute",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    merchant_id: Mapped[int] = mapped_column(ForeignKey("merchants.id"))
    dispute_id: Mapped[int] = mapped_column(BigInteger)
    kind: Mapped[str]
    source_ref: Mapped[str]
    content: Mapped[str] = mapped_column(Text)


class ResponseDraft(Base):
    __tablename__ = "response_drafts"
    __table_args__ = (
        UniqueConstraint("merchant_id", "id", name="uq_response_drafts_merchant_id_id"),
        UniqueConstraint("dispute_id", "revision", name="uq_response_drafts_dispute_revision"),
        CheckConstraint(
            "grounding_passed IS DISTINCT FROM FALSE OR (approved_by IS NULL AND approved_at IS NULL)",
            name="ck_response_drafts_failed_grounding_unapproved",
        ),
        ForeignKeyConstraint(
            ["merchant_id", "dispute_id"], ["disputes.merchant_id", "disputes.id"],
            name="fk_response_drafts_merchant_dispute",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    merchant_id: Mapped[int] = mapped_column(ForeignKey("merchants.id"))
    dispute_id: Mapped[int] = mapped_column(BigInteger)
    revision: Mapped[int]
    body: Mapped[str] = mapped_column(Text)
    evidence_item_ids: Mapped[list[int]] = mapped_column(JSON, default=list, server_default=text("'[]'"))
    grounding_passed: Mapped[bool | None]
    grounding_failures: Mapped[list[str]] = mapped_column(JSON, default=list, server_default=text("'[]'"))
    fallback_reason: Mapped[str | None]
    approved_by: Mapped[str | None]
    approved_at: Mapped[datetime | None]


class Submission(Base):
    __tablename__ = "submissions"
    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_submissions_idempotency_key"),
        ForeignKeyConstraint(
            ["merchant_id", "draft_id"], ["response_drafts.merchant_id", "response_drafts.id"],
            name="fk_submissions_merchant_draft",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    merchant_id: Mapped[int] = mapped_column(ForeignKey("merchants.id"))
    draft_id: Mapped[int] = mapped_column(BigInteger)
    idempotency_key: Mapped[str]
    status: Mapped[str]
    submitted_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    payload_hash: Mapped[str | None] = mapped_column(String(64))
    error_code: Mapped[str | None] = mapped_column(String(80))


class AuditLog(Base):
    __tablename__ = "audit_log"
    __table_args__ = (
        ForeignKeyConstraint(["merchant_id", "reviewer_id"], ["reviewers.merchant_id", "reviewers.id"],
                             name="fk_audit_log_merchant_reviewer"),
        ForeignKeyConstraint(["merchant_id", "draft_id"], ["response_drafts.merchant_id", "response_drafts.id"],
                             name="fk_audit_log_merchant_draft"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    merchant_id: Mapped[int] = mapped_column(ForeignKey("merchants.id"))
    reviewer_id: Mapped[int] = mapped_column(BigInteger)
    draft_id: Mapped[int] = mapped_column(BigInteger)
    action: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
