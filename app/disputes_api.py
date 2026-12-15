import base64
import binascii
import json
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal

from fastapi import HTTPException
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from app.drafting import DraftRequest, missing_evidence_labels
from app.models import Dispute, DisputeScore, EvidenceItem, ResponseDraft

HOUR = timedelta(hours=1)


def encode_cursor(dispute: Dispute) -> str:
    deadline = dispute.response_due_at
    payload = json.dumps([deadline.isoformat() if deadline else None, dispute.id], separators=(",", ":"))
    return base64.urlsafe_b64encode(payload.encode()).decode().rstrip("=")


def decode_cursor(cursor: str) -> tuple[datetime | None, int]:
    try:
        data = base64.b64decode(cursor + "=" * (-len(cursor) % 4), altchars=b"-_", validate=True)
        timestamp, dispute_id = json.loads(data)
        if type(dispute_id) is not int or not 0 < dispute_id < 2**63:
            raise ValueError
        deadline = None if timestamp is None else datetime.fromisoformat(timestamp)
        if deadline is not None and deadline.utcoffset() is None:
            raise ValueError
    except (binascii.Error, TypeError, ValueError, UnicodeError):
        raise HTTPException(status_code=400, detail="Invalid cursor") from None
    return deadline, dispute_id


def dispute_views(
    session: Session, merchant_id: int, disputes: list[Dispute], *, detail: bool = False, demo: bool = False,
) -> list[dict]:
    if not disputes:
        return []
    dispute_ids = [dispute.id for dispute in disputes]
    by_dispute = defaultdict(list)
    for item in session.scalars(select(EvidenceItem).where(
        EvidenceItem.merchant_id == merchant_id, EvidenceItem.dispute_id.in_(dispute_ids),
    ).order_by(EvidenceItem.id)):
        by_dispute[item.dispute_id].append(item)

    scores = {score.dispute_id: score for score in session.scalars(
        select(DisputeScore).where(DisputeScore.merchant_id == merchant_id, DisputeScore.dispute_id.in_(dispute_ids))
        .distinct(DisputeScore.dispute_id).order_by(DisputeScore.dispute_id, DisputeScore.scored_at.desc(), DisputeScore.id.desc())
    )}
    drafts = {draft.dispute_id: draft for draft in session.scalars(
        select(ResponseDraft).where(ResponseDraft.merchant_id == merchant_id, ResponseDraft.dispute_id.in_(dispute_ids))
        .distinct(ResponseDraft.dispute_id).order_by(ResponseDraft.dispute_id, ResponseDraft.revision.desc())
    )}
    now = datetime.now(UTC)
    result = []
    for dispute in disputes:
        evidence = by_dispute[dispute.id]
        draft = drafts.get(dispute.id)
        score = scores.get(dispute.id)
        deadline = dispute.response_due_at
        probability = "insufficient data"
        if score is not None:
            probability = int((Decimal(str(score.win_probability)) * 100).to_integral_value(rounding=ROUND_HALF_UP))
        latest_draft = {"revision": draft.revision, "grounding_passed": draft.grounding_passed} if draft else None
        item = {
            "id": dispute.id, "reason": dispute.reason, "amount_minor": dispute.amount_minor,
            "currency": dispute.currency, "status": dispute.status, "response_due_at": deadline,
            "hours_left": (deadline - now) // HOUR if deadline else None,
            "win_probability": probability,
            "missing_evidence": missing_evidence_labels(DraftRequest(dispute.reason, dispute.amount_minor,
                                                                      dispute.currency, deadline, evidence)),
            "latest_draft": latest_draft,
        }
        if demo:
            item["model_version"] = score.model_version if score else None
            if latest_draft is not None:
                latest_draft["approved_at"] = draft.approved_at
        if detail:
            item.update(stripe_dispute_id=dispute.stripe_dispute_id, order_id=dispute.order_id,
                        last_stripe_event_at=dispute.last_stripe_event_at, outcome=dispute.outcome,
                        evidence_items=[{"id": row.id, "kind": row.kind, "source_ref": row.source_ref,
                                         "content": row.content} for row in evidence])
            if latest_draft is not None:
                latest_draft.update(text=draft.body, evidence_item_ids=draft.evidence_item_ids,
                                    grounding_failures=draft.grounding_failures, fallback_reason=draft.fallback_reason)
        result.append(item)
    return result


def list_disputes(session: Session, merchant_id: int, limit: int, cursor: str | None) -> dict:
    statement = select(Dispute).where(Dispute.merchant_id == merchant_id)
    if cursor is not None:
        deadline, dispute_id = decode_cursor(cursor)
        if deadline is None:
            statement = statement.where(Dispute.response_due_at.is_(None), Dispute.id > dispute_id)
        else:
            statement = statement.where(or_(
                Dispute.response_due_at > deadline,
                and_(Dispute.response_due_at == deadline, Dispute.id > dispute_id),
                Dispute.response_due_at.is_(None),
            ))
    rows = list(session.scalars(statement.order_by(Dispute.response_due_at.asc().nulls_last(), Dispute.id).limit(limit + 1)))
    page = rows[:limit]
    return {"items": dispute_views(session, merchant_id, page),
            "next_cursor": encode_cursor(page[-1]) if len(rows) > limit else None}
