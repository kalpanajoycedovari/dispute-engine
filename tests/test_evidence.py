from datetime import UTC, datetime

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.evidence import assemble_dispute_evidence, assemble_evidence
from app.models import Dispute, EvidenceItem, Merchant, Order


@pytest.fixture
def delivered_order():
    return Order(
        stripe_payment_id="pi_evidence_test",
        amount_minor=100,
        currency="GBP",
        product_description="Synthetic test widget",
        shipping_carrier="Synthetic test carrier",
        tracking_number="FAKE-TRACKING-1",
        fulfilled_at=datetime(2026, 12, 9, tzinfo=UTC),
        delivered_at=datetime(2026, 12, 11, tzinfo=UTC),
    )


def test_fraudulent_dispute_uses_all_available_delivery_evidence(delivered_order):
    evidence, missing = assemble_evidence(Dispute(reason="fraudulent"), delivered_order)

    assert {item.kind: item.content for item in evidence} == {
        "product_description": "Synthetic test widget",
        "shipping_date": "2026-12-09",
        "shipping_carrier": "Synthetic test carrier",
        "shipping_tracking_number": "FAKE-TRACKING-1",
        "uncategorized_text": "Delivered on 2026-12-11 (UTC).",
    }
    assert missing == []


def test_dispute_without_order_lists_every_item_as_missing():
    evidence, missing = assemble_evidence(Dispute(reason="product_not_received"), None)

    assert evidence == []
    assert missing == ["shipping_date", "shipping_carrier", "shipping_tracking_number", "uncategorized_text"]


def create_merchant_dispute(session, order):
    merchant = Merchant(stripe_account_id="acct_evidence_test")
    session.add(merchant)
    session.flush()
    order.merchant_id = merchant.id
    session.add(order)
    session.flush()
    dispute = Dispute(
        merchant_id=merchant.id,
        order_id=order.id,
        stripe_dispute_id="dp_evidence_test",
        amount_minor=100,
        currency="GBP",
        reason="fraudulent",
        status="needs_response",
    )
    session.add(dispute)
    session.flush()
    return dispute


def evidence_rows(session, dispute):
    return session.execute(
        select(EvidenceItem.id, EvidenceItem.kind, EvidenceItem.content)
        .where(EvidenceItem.merchant_id == dispute.merchant_id, EvidenceItem.dispute_id == dispute.id)
        .order_by(EvidenceItem.kind)
    ).all()


def test_service_replaces_evidence_without_duplicate_rows(test_database_engine, delivered_order):
    with Session(test_database_engine) as session:
        dispute = create_merchant_dispute(session, delivered_order)
        arguments = {"merchant_id": dispute.merchant_id, "dispute_id": dispute.id}
        assemble_dispute_evidence(session, **arguments)
        original_rows = evidence_rows(session, dispute)
        assert len(original_rows) == 5

        assemble_dispute_evidence(session, **arguments)
        assert evidence_rows(session, dispute) == original_rows

        delivered_order.shipping_carrier = None
        delivered_order.product_description = "Updated synthetic widget"
        _, _, missing = assemble_dispute_evidence(session, **arguments)
        assert missing == ["shipping_carrier"]
        evidence = {row.kind: row.content for row in evidence_rows(session, dispute)}
        assert "shipping_carrier" not in evidence
        assert evidence["product_description"] == "Updated synthetic widget"


def test_service_does_not_write_evidence_for_another_merchant(test_database_engine, delivered_order):
    with Session(test_database_engine) as session:
        dispute = create_merchant_dispute(session, delivered_order)
        other_merchant = Merchant(stripe_account_id="acct_evidence_other")
        session.add(other_merchant)
        session.flush()
        assemble_dispute_evidence(session, merchant_id=dispute.merchant_id, dispute_id=dispute.id)
        original_rows = evidence_rows(session, dispute)

        with pytest.raises(LookupError, match="Dispute not found for merchant"):
            assemble_dispute_evidence(session, merchant_id=other_merchant.id, dispute_id=dispute.id)

        assert evidence_rows(session, dispute) == original_rows
        assert session.scalars(select(EvidenceItem.id).where(EvidenceItem.merchant_id == other_merchant.id)).all() == []
