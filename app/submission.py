import hashlib
import json
import re
from datetime import UTC, datetime, timedelta

import stripe
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.drafting import Draft, DraftRequest, grounding_failures, incomplete_reason, render_evidence
from app.models import ApiKey, AuditLog, Dispute, EvidenceItem, ResponseDraft, Submission

RETRY_WINDOW = timedelta(hours=23)
TEST_OUTCOMES = {"winning_evidence", "losing_evidence"}
STRIPE_EVIDENCE_FIELDS = {
    "product_description", "shipping_carrier", "shipping_tracking_number", "shipping_date",
    "duplicate_charge_id", "duplicate_charge_explanation",
}


def locked_dispute(session: Session, merchant_id: int, dispute_id: int) -> Dispute:
    dispute = session.scalar(select(Dispute).where(
        Dispute.merchant_id == merchant_id, Dispute.id == dispute_id,
    ).with_for_update().execution_options(populate_existing=True))
    if dispute is None:
        raise HTTPException(404, "Dispute not found")
    return dispute


def latest_draft(session: Session, dispute: Dispute) -> ResponseDraft:
    draft = session.scalar(select(ResponseDraft).where(
        ResponseDraft.merchant_id == dispute.merchant_id, ResponseDraft.dispute_id == dispute.id,
    ).order_by(ResponseDraft.revision.desc()).limit(1))
    if draft is None:
        raise HTTPException(409, "Dispute has no draft")
    return draft


def checked_evidence(session: Session, dispute: Dispute, draft: ResponseDraft) -> list[EvidenceItem]:
    evidence = list(session.scalars(select(EvidenceItem).where(
        EvidenceItem.merchant_id == dispute.merchant_id, EvidenceItem.dispute_id == dispute.id,
    )))
    candidate = Draft(draft.body, draft.evidence_item_ids)
    request = DraftRequest(dispute.reason, dispute.amount_minor, dispute.currency, dispute.response_due_at, evidence)
    if (draft.grounding_passed is not True or grounding_failures(candidate, evidence)
            or incomplete_reason(candidate, request)):
        raise HTTPException(409, "Draft must pass grounding and completeness")
    return [item for item in evidence if item.id in draft.evidence_item_ids and render_evidence(item) is not None]


def approve_draft(session: Session, reviewer: ApiKey, dispute_id: int, revision: int) -> ResponseDraft:
    dispute = locked_dispute(session, reviewer.merchant_id, dispute_id)
    draft = latest_draft(session, dispute)
    if revision != draft.revision:
        raise HTTPException(409, "Only the latest draft can be approved")
    checked_evidence(session, dispute, draft)
    if draft.approved_by is None or draft.approved_at is None:
        draft.approved_by = str(reviewer.reviewer_id)
        draft.approved_at = datetime.now(UTC)
        session.add(AuditLog(merchant_id=reviewer.merchant_id, reviewer_id=reviewer.reviewer_id,
                             draft_id=draft.id, action="approved", created_at=draft.approved_at))
    return draft


def send_to_stripe(stripe_key: str, dispute_id: str, evidence: dict[str, str], idempotency_key: str) -> None:
    client = stripe.StripeClient(stripe_key, max_network_retries=0, http_client=stripe.RequestsClient(timeout=15))
    client.v1.disputes.update(dispute_id, {"evidence": evidence, "submit": True}, {"idempotency_key": idempotency_key})


def submission_result(submission: Submission) -> dict:
    return {"submission_id": submission.id, "status": submission.status, "idempotency_key": submission.idempotency_key}


def submit_dispute(
    session: Session, reviewer: ApiKey, dispute_id: int, stripe_key: str, *, test_phrase: str | None = None,
) -> dict:
    merchant_id, reviewer_id = reviewer.merchant_id, reviewer.reviewer_id
    dispute = locked_dispute(session, merchant_id, dispute_id)
    draft = latest_draft(session, dispute)
    if draft.approved_by is None or draft.approved_at is None:
        raise HTTPException(409, "The latest draft requires approval")
    attempt = session.scalar(select(Submission).join(ResponseDraft, (ResponseDraft.id == Submission.draft_id)
        & (ResponseDraft.merchant_id == Submission.merchant_id)).where(
            Submission.merchant_id == merchant_id, ResponseDraft.dispute_id == dispute_id,
        ).order_by(Submission.id).limit(1))
    if attempt is not None:
        if attempt.draft_id != draft.id:
            raise HTTPException(409, "A submission already exists for another revision")
        if attempt.status == "submitted":
            return submission_result(attempt)
        if datetime.now(UTC) - attempt.created_at >= RETRY_WINDOW:
            raise HTTPException(409, "Stripe retry window has expired")

    if dispute.response_due_at is None or dispute.response_due_at <= datetime.now(UTC):
        raise HTTPException(409, "Dispute has no active response deadline")
    if dispute.status not in {"needs_response", "warning_needs_response"}:
        raise HTTPException(409, "Dispute is no longer awaiting evidence")
    if not stripe_key.startswith("sk_test_"):
        raise HTTPException(503, "A Stripe test-mode key is required")
    if test_phrase is not None and test_phrase not in TEST_OUTCOMES:
        raise ValueError("Unknown Stripe sandbox outcome phrase")
    if test_phrase is None and draft.body.strip() in TEST_OUTCOMES:
        raise HTTPException(409, "Simulation phrases require the sandbox script")

    payload = {item.kind: item.content for item in checked_evidence(session, dispute, draft)
               if item.kind in STRIPE_EVIDENCE_FIELDS}
    payload["uncategorized_text"] = draft.body if test_phrase is None else test_phrase
    payload_hash = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    if attempt is None:
        stripe_dispute_id, draft_id = dispute.stripe_dispute_id, draft.id
        attempt = Submission(merchant_id=merchant_id, draft_id=draft_id, status="pending",
                             payload_hash=payload_hash,
                             idempotency_key=f"dispute-{dispute_id}-revision-{draft.revision}-{stripe_dispute_id}")
        session.add(attempt)
        session.commit()
        # Repeat all checks under the dispute lock once the retry key is durable.
        return submit_dispute(session, reviewer, dispute_id, stripe_key, test_phrase=test_phrase)
    if attempt.payload_hash != payload_hash:
        raise HTTPException(409, "The evidence differs from the recorded submission attempt")

    try:
        send_to_stripe(stripe_key, dispute.stripe_dispute_id, payload, attempt.idempotency_key)
    except stripe.StripeError as error:
        code = error.code or "stripe_error"
        attempt.error_code = code if re.fullmatch(r"[a-z0-9_]{1,80}", code) else "stripe_error"
        attempt.status = "failed"
        session.commit()
        raise HTTPException(502, "Stripe submission failed") from None

    attempt.status = "submitted"
    attempt.error_code = None
    attempt.submitted_at = datetime.now(UTC)
    session.add(AuditLog(merchant_id=merchant_id, reviewer_id=reviewer_id, draft_id=draft.id,
                         action="submitted", created_at=attempt.submitted_at))
    result = submission_result(attempt)
    session.commit()
    return result
