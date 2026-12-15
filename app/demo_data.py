from datetime import UTC, datetime, timedelta
from random import choice

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.drafting import TemplateDraftingProvider, draft_dispute
from app.evidence import assemble_dispute_evidence
from app.models import AuditLog, Dispute, Merchant, Order, ResponseDraft, Reviewer, Submission
from app.scoring import DisputeScorer
from app.submission import checked_evidence, latest_draft, locked_dispute
from fastapi import HTTPException

DEMO_ACCOUNT = "acct_recruiter_demo"
DEMO_PREFIX = "recruiter_demo_"
RESOLUTION_DELAY = timedelta(seconds=4)

CASES = (
    ("fraudulent", 4200, 16, "Canvas tote", "delivered"),
    ("product_not_received", 100, 28, "Sample bookmark", "delivered"),
    ("duplicate", 7400, 44, "Desk lamp", "delivered"),
    ("product_unacceptable", 2999, 72, "Ceramic planter", "delivered"),
    ("product_not_received", 12500, 104, "Wool throw", "dispatched"),
    ("general", 1850, 128, "Pocket notebook", "delivered"),
    ("fraudulent", 8990, 152, "Travel organiser", "untracked"),
    ("general", 6400, 192, "Desk tray", "unlinked"),
)


def seed_demo(session: Session) -> tuple[int, int]:
    session.execute(insert(Merchant).values(stripe_account_id=DEMO_ACCOUNT).on_conflict_do_nothing(
        constraint="uq_merchants_stripe_account_id",
    ))
    merchant = session.scalars(select(Merchant).where(Merchant.stripe_account_id == DEMO_ACCOUNT).with_for_update()).one()
    merchant_id = merchant.id
    reviewer_id = session.scalar(select(Reviewer.id).where(
        Reviewer.merchant_id == merchant_id, Reviewer.display_name == "Demo reviewer",
    ).order_by(Reviewer.id).limit(1))
    if reviewer_id is None:
        reviewer = Reviewer(merchant_id=merchant_id, display_name="Demo reviewer")
        session.add(reviewer)
        session.flush()
        reviewer_id = reviewer.id

    if session.scalar(select(Dispute.id).where(Dispute.merchant_id == merchant_id).limit(1)) is None:
        scorer, drafter = DisputeScorer.from_path(), TemplateDraftingProvider()
        now = datetime.now(UTC)
        for number, (reason, amount, hours, product, delivery) in enumerate(CASES, start=1):
            order = None
            if delivery != "unlinked":
                order = Order(
                    merchant_id=merchant_id, stripe_payment_id=f"{DEMO_PREFIX}payment_{number}",
                    amount_minor=amount, currency="GBP", product_description=product,
                    fulfilled_at=now - timedelta(days=12),
                    delivered_at=now - timedelta(days=9) if delivery == "delivered" else None,
                    shipping_carrier="Example Parcel",
                    tracking_number=None if delivery == "untracked" else f"SYNTH-PARCEL-{number:03d}",
                )
                session.add(order)
                session.flush()
            dispute = Dispute(
                merchant_id=merchant_id, stripe_dispute_id=f"{DEMO_PREFIX}case_{number}",
                order_id=order.id if order else None, amount_minor=amount, currency="GBP",
                reason=reason, status="needs_response", response_due_at=now + timedelta(hours=hours),
                last_stripe_event_at=now - timedelta(days=2),
            )
            session.add(dispute)
            session.flush()
            assemble_dispute_evidence(session, merchant_id=merchant_id, dispute_id=dispute.id)
            scorer.score_dispute(session, merchant_id=merchant_id, dispute_id=dispute.id, as_of=now)
            draft_dispute(session, merchant_id=merchant_id, dispute_id=dispute.id, provider=drafter)
    return merchant_id, reviewer_id


def simulate_submission(session: Session, merchant_id: int, reviewer_id: int, dispute_id: int) -> None:
    dispute = locked_dispute(session, merchant_id, dispute_id)
    if not dispute.stripe_dispute_id.startswith(DEMO_PREFIX):
        raise HTTPException(404, "Dispute not found")
    draft = latest_draft(session, dispute)
    now = datetime.now(UTC)
    key = f"demo-submission-{merchant_id}-{dispute.id}-{draft.revision}"
    if session.scalar(select(Submission.id).where(
        Submission.merchant_id == merchant_id, Submission.idempotency_key == key,
    )) is not None:
        return
    if draft.approved_at is None or draft.approved_by != str(reviewer_id):
        raise HTTPException(409, "Approve the latest draft first")
    if dispute.status != "needs_response" or dispute.response_due_at is None or dispute.response_due_at <= now:
        raise HTTPException(409, "Dispute has no active response deadline")
    checked_evidence(session, dispute, draft)
    dispute.status = "under_review"
    session.add_all([
        Submission(merchant_id=merchant_id, draft_id=draft.id, idempotency_key=key,
                   status="simulated", submitted_at=now),
        AuditLog(merchant_id=merchant_id, reviewer_id=reviewer_id, draft_id=draft.id,
                 action="submitted", created_at=now),
    ])


def resolve_demo_submissions(session: Session, merchant_id: int, now: datetime) -> None:
    due = session.scalars(
        select(ResponseDraft.dispute_id)
        .join(Submission, Submission.draft_id == ResponseDraft.id)
        .where(ResponseDraft.merchant_id == merchant_id, Submission.merchant_id == merchant_id,
               Submission.status == "simulated", Submission.submitted_at <= now - RESOLUTION_DELAY)
        .join(Dispute, Dispute.id == ResponseDraft.dispute_id)
        .where(Dispute.merchant_id == merchant_id, Dispute.status == "under_review")
    )
    for dispute_id in due:
        outcome = choice(("won", "lost"))
        session.execute(update(Dispute).where(
            Dispute.merchant_id == merchant_id, Dispute.id == dispute_id,
            Dispute.status == "under_review",
        ).values(status=outcome, outcome=outcome))
