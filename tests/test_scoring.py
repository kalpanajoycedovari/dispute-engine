from datetime import UTC, datetime, timedelta

import pandas as pd
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.features import features_hash
from app.models import Dispute, DisputeScore, EvidenceItem, Merchant, Order
from app.scoring import DisputeScorer, build_dispute_features
from ml.train import training_features

AS_OF = datetime(2026, 12, 12, tzinfo=UTC)
DISPUTE_FACTS = {
    "amount_minor": 3_000,
    "currency": "GBP",
    "reason": "fraudulent",
    "status": "needs_response",
    "last_stripe_event_at": AS_OF - timedelta(days=2),
    "response_due_at": AS_OF + timedelta(days=9),
}


@pytest.fixture
def session(test_database_engine):
    with Session(test_database_engine) as db_session:
        yield db_session


@pytest.fixture(scope="module")
def scorer():
    return DisputeScorer.from_path()


def create_dispute(session, suffix="a", *, with_order=True, with_evidence=True):
    merchant = Merchant(stripe_account_id=f"acct_scoring_{suffix}")
    session.add(merchant)
    session.flush()
    order = None
    if with_order:
        order = Order(
            merchant_id=merchant.id, stripe_payment_id=f"pi_scoring_{suffix}", amount_minor=3_000,
            currency="GBP", fulfilled_at=AS_OF - timedelta(days=10), delivered_at=AS_OF - timedelta(days=4),
            tracking_number="FAKE-TRACKING-1",
        )
        session.add(order)
        session.flush()
    dispute = Dispute(
        merchant_id=merchant.id, stripe_dispute_id=f"du_scoring_{suffix}",
        order_id=order.id if order else None, **DISPUTE_FACTS,
    )
    session.add(dispute)
    session.flush()
    if with_evidence:
        session.add(EvidenceItem(
            merchant_id=merchant.id, dispute_id=dispute.id, kind="shipping_tracking_number",
            source_ref=f"orders/{dispute.order_id}", content="FAKE-TRACKING-1",
        ))
    return dispute


def score_rows(session, dispute):
    return session.scalars(
        select(DisputeScore).where(DisputeScore.merchant_id == dispute.merchant_id, DisputeScore.dispute_id == dispute.id)
        .order_by(DisputeScore.id)
    ).all()


def test_training_serving_feature_parity(session):
    dispute = create_dispute(session)
    synthetic = pd.DataFrame([{
        "reason": "fraudulent", "amount_minor": 3_000, "evidence_kinds": "shipping_tracking_number",
        "tracking_available": True, "order_date": AS_OF - timedelta(days=10),
        "dispute_date": AS_OF - timedelta(days=2), "delivered_at": AS_OF - timedelta(days=4),
        "response_due_at": AS_OF + timedelta(days=9), "responding_at": AS_OF,
        "evidence_count": 99,
    }])
    training = training_features(synthetic).iloc[0].to_dict()

    assert build_dispute_features(session, dispute, AS_OF) == training
    assert training["evidence_count"] == 1


def test_scoring_twice_keeps_both_predictions(session, scorer):
    dispute = create_dispute(session)
    for scored_at in (AS_OF, AS_OF + timedelta(days=1)):
        result = scorer.score_dispute(session, merchant_id=dispute.merchant_id, dispute_id=dispute.id, as_of=scored_at)
        assert 0 <= result.win_probability <= 1

    first, second = score_rows(session, dispute)
    assert first.id != second.id
    assert first.scored_at == AS_OF
    assert second.scored_at == AS_OF + timedelta(days=1)
    assert first.model_version == second.model_version == scorer.version
    assert first.features_hash != second.features_hash


@pytest.mark.parametrize("with_order,with_evidence", [(False, False), (True, False)])
def test_missing_order_or_evidence_produces_no_score(session, scorer, with_order, with_evidence):
    dispute = create_dispute(session, with_order=with_order, with_evidence=with_evidence)

    result = scorer.score_dispute(session, merchant_id=dispute.merchant_id, dispute_id=dispute.id, as_of=AS_OF)

    assert result.win_probability is None
    assert score_rows(session, dispute) == []


def test_scoring_reads_only_merchant_owned_orders_and_evidence(session, scorer):
    dispute_a = create_dispute(session)
    dispute_b = create_dispute(session, suffix="b")

    with pytest.raises(LookupError, match="Dispute not found for merchant"):
        scorer.score_dispute(session, merchant_id=dispute_a.merchant_id, dispute_id=dispute_b.id, as_of=AS_OF)

    # Probe the query scopes directly with references PostgreSQL would reject on insert.
    foreign_order = Dispute(id=dispute_a.id, merchant_id=dispute_a.merchant_id, order_id=dispute_b.order_id, **DISPUTE_FACTS)
    foreign_evidence = Dispute(id=dispute_b.id, merchant_id=dispute_a.merchant_id, order_id=dispute_a.order_id, **DISPUTE_FACTS)
    assert build_dispute_features(session, foreign_order, AS_OF) is None
    assert build_dispute_features(session, foreign_evidence, AS_OF) is None
    assert score_rows(session, dispute_b) == []


def test_features_hash_is_independent_of_dictionary_order():
    features = {"reason": "fraudulent", "evidence_count": 1, "tracking_present": True}
    original = features_hash(features)

    assert len(original) == 64
    assert original == features_hash(dict(reversed(list(features.items()))))
    assert original != features_hash({**features, "evidence_count": 2})
