from dataclasses import dataclass
from datetime import UTC

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.models import Dispute, EvidenceItem, Order

DELIVERY_FIELDS = ("shipping_date", "shipping_carrier", "shipping_tracking_number", "uncategorized_text")
CHECKLISTS = {
    "fraudulent": ("product_description", *DELIVERY_FIELDS),
    "product_not_received": DELIVERY_FIELDS,
    "product_unacceptable": ("product_description", "uncategorized_text"),
    "duplicate": ("product_description", "duplicate_charge_id", "duplicate_charge_explanation"),
    "general": ("product_description", *DELIVERY_FIELDS),
}


@dataclass(frozen=True)
class AssembledEvidence:
    kind: str
    source_ref: str
    content: str


def assemble_evidence(dispute: Dispute, order: Order | None) -> tuple[list[AssembledEvidence], list[str]]:
    checklist = CHECKLISTS.get(dispute.reason, CHECKLISTS["general"])
    if order is None:
        return [], list(checklist)

    facts = {
        "product_description": order.product_description,
        "shipping_date": order.fulfilled_at.astimezone(UTC).date().isoformat() if order.fulfilled_at else None,
        "shipping_carrier": order.shipping_carrier,
        "shipping_tracking_number": order.tracking_number,
        "uncategorized_text": (
            f"Delivered on {order.delivered_at.astimezone(UTC).date().isoformat()} (UTC)."
            if order.delivered_at else None
        ),
    }
    evidence = []
    missing = []
    for field in checklist:
        content = (facts.get(field) or "").strip()
        if content:
            evidence.append(AssembledEvidence(field, f"orders/{order.id}", content))
        else:
            missing.append(field)
    return evidence, missing


def assemble_dispute_evidence(
    session: Session, *, merchant_id: int, dispute_id: int,
) -> tuple[str, list[AssembledEvidence], list[str]]:
    """Replace this merchant's evidence for the dispute in the caller's transaction."""
    dispute = session.scalars(
        select(Dispute)
        .where(Dispute.merchant_id == merchant_id, Dispute.id == dispute_id)
        .with_for_update()
    ).one_or_none()
    if dispute is None:
        raise LookupError("Dispute not found for merchant")

    order = session.scalars(
        select(Order).where(Order.merchant_id == merchant_id, Order.id == dispute.order_id)
    ).one_or_none()
    evidence, missing = assemble_evidence(dispute, order)

    # The dispute lock serializes upserts and deletion of obsolete fields.
    if evidence:
        records = insert(EvidenceItem).values([
            {
                "merchant_id": merchant_id,
                "dispute_id": dispute_id,
                "kind": item.kind,
                "source_ref": item.source_ref,
                "content": item.content,
            }
            for item in evidence
        ])
        session.execute(records.on_conflict_do_update(
            constraint="uq_evidence_items_dispute_kind",
            set_={"source_ref": records.excluded.source_ref, "content": records.excluded.content},
            where=EvidenceItem.merchant_id == merchant_id,
        ))
    session.execute(
        delete(EvidenceItem).where(
            EvidenceItem.merchant_id == merchant_id,
            EvidenceItem.dispute_id == dispute_id,
            EvidenceItem.kind.not_in([item.kind for item in evidence]),
        )
    )
    return dispute.reason, evidence, missing
