import logging
from datetime import UTC, datetime
from typing import Annotated

import stripe
from fastapi import HTTPException
from pydantic import BaseModel, Field, StrictInt
from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.engine import Connection, Engine

from app.models import Dispute, Merchant, Order, ProcessedEvent

logger = logging.getLogger(__name__)
DEMO_STRIPE_ACCOUNT_ID = "acct_demo"
DISPUTE_EVENT_TYPES = {
    "charge.dispute.created",
    "charge.dispute.updated",
    "charge.dispute.closed",
}


class EvidenceDetails(BaseModel):
    due_by: StrictInt | None = None


class PaymentIntentRef(BaseModel):
    id: str


class DisputePayload(BaseModel):
    id: str
    amount: Annotated[StrictInt, Field(ge=0, le=2**63 - 1)]
    currency: Annotated[str, Field(pattern=r"^[A-Za-z]{3}$")]
    reason: str
    status: str
    evidence_details: EvidenceDetails | None = None
    payment_intent: str | PaymentIntentRef | None = None


def seed_demo_merchant(connection: Connection) -> int:
    merchant_id = connection.execute(
        insert(Merchant)
        .values(stripe_account_id=DEMO_STRIPE_ACCOUNT_ID)
        .on_conflict_do_nothing(constraint="uq_merchants_stripe_account_id")
        .returning(Merchant.id)
    ).scalar_one_or_none()
    if merchant_id is None:
        merchant_id = connection.execute(
            select(Merchant.id).where(Merchant.stripe_account_id == DEMO_STRIPE_ACCOUNT_ID)
        ).scalar_one()
    return merchant_id


def upsert_dispute(
    connection: Connection,
    merchant_id: int,
    dispute: DisputePayload,
    event_at: datetime,
    response_due_at: datetime | None,
    *,
    closed: bool = False,
) -> None:
    payment_intent = dispute.payment_intent
    payment_id = payment_intent.id if isinstance(payment_intent, PaymentIntentRef) else payment_intent
    order_id = None
    if payment_id is not None:
        order_id = connection.execute(
            select(Order.id).where(Order.merchant_id == merchant_id, Order.stripe_payment_id == payment_id)
        ).scalar_one_or_none()
    if order_id is None:
        logger.warning("No matching order for dispute_id=%s", dispute.id)

    outcome = dispute.status if closed and dispute.status in {"won", "lost"} else None
    record = insert(Dispute).values(
        merchant_id=merchant_id,
        stripe_dispute_id=dispute.id,
        order_id=order_id,
        amount_minor=dispute.amount,
        currency=dispute.currency.upper(),
        reason=dispute.reason,
        status=dispute.status,
        response_due_at=response_due_at,
        last_stripe_event_at=event_at,
        outcome=outcome,
    )
    newer = or_(Dispute.last_stripe_event_at.is_(None), Dispute.last_stripe_event_at < event_at)
    if closed:
        newer = or_(newer, Dispute.last_stripe_event_at == event_at)
    connection.execute(
        record.on_conflict_do_update(
            constraint="uq_disputes_merchant_stripe_dispute",
            set_={
                "order_id": record.excluded.order_id,
                "amount_minor": record.excluded.amount_minor,
                "currency": record.excluded.currency,
                "reason": record.excluded.reason,
                "status": record.excluded.status,
                "response_due_at": record.excluded.response_due_at,
                "last_stripe_event_at": record.excluded.last_stripe_event_at,
                "outcome": func.coalesce(record.excluded.outcome, Dispute.outcome),
            },
            where=newer,
        )
    )


def process_stripe_webhook(engine: Engine, body: bytes, signature: str | None, secret: str) -> None:
    if not signature or not secret:
        raise HTTPException(status_code=400, detail="Invalid Stripe signature")
    try:
        event = stripe.Webhook.construct_event(body, signature, secret)
    except (stripe.SignatureVerificationError, AttributeError, TypeError, ValueError):
        raise HTTPException(status_code=400, detail="Invalid Stripe webhook") from None

    if event.get("livemode") is not False:
        raise HTTPException(status_code=400, detail="Expected a Stripe test-mode event")
    event_id = event.get("id")
    event_type = event.get("type")
    if not isinstance(event_id, str) or not event_id or not isinstance(event_type, str) or not event_type:
        raise HTTPException(status_code=400, detail="Invalid Stripe event")

    dispute = None
    with engine.begin() as connection:
        merchant_id = seed_demo_merchant(connection)
        event_inserted = connection.execute(
            insert(ProcessedEvent)
            .values(merchant_id=merchant_id, stripe_event_id=event_id)
            .on_conflict_do_nothing(constraint="uq_processed_events_stripe_event_id")
            .returning(ProcessedEvent.stripe_event_id)
        ).scalar_one_or_none()
        if event_inserted is None:
            connection.rollback()
            return
        if event_type in DISPUTE_EVENT_TYPES:
            try:
                dispute = DisputePayload.model_validate(event["data"]["object"])
                created = event["created"]
                if type(created) is not int:
                    raise ValueError
                event_at = datetime.fromtimestamp(created, UTC)
                due_by = dispute.evidence_details.due_by if dispute.evidence_details else None
                response_due_at = datetime.fromtimestamp(due_by, UTC) if due_by else None
            except (KeyError, TypeError, ValueError, OverflowError, OSError):
                raise HTTPException(status_code=400, detail="Invalid Stripe dispute event") from None
            upsert_dispute(connection, merchant_id, dispute, event_at, response_due_at,
                           closed=event_type == "charge.dispute.closed")

    logger.info("event_id=%s event_type=%s dispute_id=%s", event_id, event_type, dispute.id if dispute else None)
