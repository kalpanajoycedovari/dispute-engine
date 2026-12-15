import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.drafting import Draft, DraftRequest, TemplateDraftingProvider, check_grounding, draft_dispute
from app.models import Dispute, EvidenceItem, Merchant, ResponseDraft


@pytest.fixture
def complete_evidence():
    entries = {
        "product_description": "Synthetic test widget",
        "shipping_date": "2026-12-09",
        "shipping_carrier": "Synthetic Test Carrier",
        "shipping_tracking_number": "FAKE-TRACKING-1",
        "uncategorized_text": "Delivered on 2026-12-11 (UTC).",
    }
    return [EvidenceItem(id=index, kind=kind, content=content) for index, (kind, content) in enumerate(entries.items(), 1)]


def test_fully_evidenced_template_passes_grounding(complete_evidence):
    request = DraftRequest("fraudulent", 100, "GBP", None, complete_evidence)
    provider = TemplateDraftingProvider()
    draft = provider.draft(request)

    assert draft == provider.draft(request)
    assert draft.evidence_item_ids == [1, 2, 3, 4, 5]
    assert "Delivery date: 2026-12-11" in draft.text
    assert "Missing evidence" not in draft.text
    assert check_grounding(draft.text, complete_evidence) == []


def test_grounding_lists_unsupported_dates_tracking_amounts_and_carriers(complete_evidence):
    draft = "Shipped on 12 December 2026 via DHL. Tracking number: FAKE-TRACKING-9. Amount: £12.50."

    assert set(check_grounding(draft, complete_evidence)) == {
        "date: 12 December 2026", "tracking number: FAKE-TRACKING-9", "amount: £12.50", "carrier: DHL",
    }
    amount = EvidenceItem(kind="order_amount", content="£12.50")
    assert check_grounding("Amount: £12.50. Shipping date: 2026-12-09", [*complete_evidence, amount]) == []


def test_template_omits_emails_and_addresses():
    evidence = [
        EvidenceItem(id=1, kind="customer_email_address", content="test-customer@example.invalid"),
        EvidenceItem(id=2, kind="shipping_address", content="123 Test Street, Example Town"),
        EvidenceItem(id=3, kind="product_description", content="Gift for test-customer@example.invalid"),
        EvidenceItem(id=4, kind="shipping_carrier", content="123 Test Street"),
    ]
    draft = TemplateDraftingProvider().draft(DraftRequest("general", 100, "GBP", None, evidence))

    assert draft.evidence_item_ids == []
    assert "Missing evidence" in draft.text
    assert "test-customer@example.invalid" not in draft.text
    assert "123 Test Street" not in draft.text
    assert check_grounding(draft.text, evidence) == []


@pytest.mark.parametrize("value", ["3 December 2026", "03/12/2026", "December 3rd, 2026"])
def test_equivalent_uk_dates_are_grounded(value):
    evidence = [EvidenceItem(kind="shipping_date", content="2026-12-03")]
    assert check_grounding(f"Shipping date: {value}", evidence) == []


@pytest.mark.parametrize("value", ["£1.00", "1 GBP", "100 pence"])
def test_equivalent_gbp_amounts_are_grounded(value):
    evidence = [EvidenceItem(kind="order_amount", content='{"amount_minor": 100, "currency": "GBP"}')]
    assert check_grounding(f"Amount: {value}", evidence) == []
    assert check_grounding("Amount: $1.00", evidence) == ["amount: $1.00"]


def test_carrier_and_tracking_ignore_case_and_space_but_not_invented_carriers():
    evidence = [
        EvidenceItem(kind="shipping_carrier", content="  Royal Mail  "),
        EvidenceItem(kind="shipping_tracking_number", content="  TEST-123  "),
    ]
    assert check_grounding("Carrier: royal mail\nTracking number: test-123", evidence) == []
    assert check_grounding("Carrier: Unverified Courier", evidence) == ["carrier: Unverified Courier"]


def seed_dispute(session, suffix):
    merchant = Merchant(stripe_account_id=f"acct_drafting_{suffix}")
    session.add(merchant)
    session.flush()
    dispute = Dispute(
        merchant_id=merchant.id, stripe_dispute_id=f"du_drafting_{suffix}",
        amount_minor=100, currency="GBP", reason="fraudulent", status="needs_response",
    )
    session.add(dispute)
    session.flush()
    evidence = EvidenceItem(
        merchant_id=merchant.id, dispute_id=dispute.id, kind="shipping_tracking_number",
        source_ref=f"order-fixture-{suffix}", content=f"TRACKING-{suffix}-1",
    )
    session.add(evidence)
    session.flush()
    return dispute, evidence


def test_drafting_twice_preserves_both_revisions(test_database_engine):
    with Session(test_database_engine) as session:
        dispute, item = seed_dispute(session, "A")
        arguments = {"merchant_id": dispute.merchant_id, "dispute_id": dispute.id, "provider": TemplateDraftingProvider()}
        first = draft_dispute(session, **arguments)
        original_body = first.body
        second = draft_dispute(session, **arguments)

        revisions = session.scalars(select(ResponseDraft).where(
            ResponseDraft.merchant_id == dispute.merchant_id, ResponseDraft.dispute_id == dispute.id,
        ).order_by(ResponseDraft.revision)).all()
        assert [revision.revision for revision in revisions] == [1, 2]
        assert first.id != second.id
        assert first.body == second.body == original_body
        assert second.grounding_passed is True
        assert second.evidence_item_ids == [item.id]


def test_failed_draft_records_its_failure_and_cannot_be_approved(test_database_engine):
    class UnsupportedProvider:
        def draft(self, request):
            return Draft("Tracking number: UNKNOWN-999", [request.evidence_items[0].id])

    with Session(test_database_engine) as session:
        dispute, _ = seed_dispute(session, "A")
        failed = draft_dispute(
            session, merchant_id=dispute.merchant_id, dispute_id=dispute.id, provider=UnsupportedProvider(),
        )
        assert failed.grounding_passed is False
        assert failed.grounding_failures == ["tracking number: UNKNOWN-999"]
        assert failed.approved_at is None and failed.approved_by is None

        with pytest.raises(IntegrityError, match="ck_response_drafts_failed_grounding_unapproved"):
            with session.begin_nested():
                failed.approved_by = "test-reviewer"
                session.flush()


def test_drafting_only_reads_its_merchants_evidence(test_database_engine):
    with Session(test_database_engine) as session:
        own_dispute, own_evidence = seed_dispute(session, "A")
        other_dispute, other_evidence = seed_dispute(session, "B")
        provider = TemplateDraftingProvider()

        with pytest.raises(LookupError, match="Dispute not found for merchant"):
            draft_dispute(session, merchant_id=own_dispute.merchant_id, dispute_id=other_dispute.id, provider=provider)

        draft = draft_dispute(session, merchant_id=own_dispute.merchant_id, dispute_id=own_dispute.id, provider=provider)
        assert draft.evidence_item_ids == [own_evidence.id]
        assert own_evidence.content in draft.body
        assert other_evidence.content not in draft.body
