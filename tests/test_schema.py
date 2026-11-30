import pytest
from sqlalchemy import insert
from sqlalchemy.exc import IntegrityError

from app.models import Dispute, Merchant, Order, ProcessedEvent, ResponseDraft


@pytest.fixture
def connection(test_database_engine):
    with test_database_engine.connect() as connection:
        yield connection


@pytest.fixture
def merchants(connection):
    create_merchant = insert(Merchant).returning(Merchant.id)
    return (
        connection.execute(create_merchant, {"stripe_account_id": "acct_test_a"}).scalar_one(),
        connection.execute(create_merchant, {"stripe_account_id": "acct_test_b"}).scalar_one(),
    )


@pytest.fixture
def dispute_values(merchants):
    merchant_a, _ = merchants
    return {
        "merchant_id": merchant_a,
        "stripe_dispute_id": "dp_test",
        "amount_minor": 100,
        "currency": "GBP",
        "reason": "fraudulent",
        "status": "needs_response",
    }


def test_duplicate_stripe_event_id_is_rejected_even_for_another_merchant(connection, merchants):
    merchant_a, merchant_b = merchants
    event = insert(ProcessedEvent).values(stripe_event_id="evt_test")
    connection.execute(event.values(merchant_id=merchant_a))

    with pytest.raises(IntegrityError) as error:
        connection.execute(event.values(merchant_id=merchant_b))
    assert error.value.orig.diag.constraint_name == "uq_processed_events_stripe_event_id"


def test_duplicate_stripe_dispute_id_for_same_merchant_is_rejected(connection, dispute_values):
    dispute = insert(Dispute).values(**dispute_values)
    connection.execute(dispute)

    with pytest.raises(IntegrityError) as error:
        connection.execute(dispute)
    assert error.value.orig.diag.constraint_name == "uq_disputes_merchant_stripe_dispute"


def test_dispute_cannot_link_to_another_merchants_order(connection, merchants, dispute_values):
    _, merchant_b = merchants
    order_id = connection.execute(
        insert(Order).returning(Order.id),
        {
            "merchant_id": merchant_b,
            "stripe_payment_id": "pi_test",
            "amount_minor": 100,
            "currency": "GBP",
        },
    ).scalar_one()

    with pytest.raises(IntegrityError) as error:
        connection.execute(insert(Dispute).values(**dispute_values, order_id=order_id))
    assert error.value.orig.diag.constraint_name == "fk_disputes_merchant_order"


def test_order_rejects_negative_amount(connection, merchants):
    merchant_a, _ = merchants
    order = insert(Order).values(
        merchant_id=merchant_a,
        stripe_payment_id="pi_test",
        amount_minor=-1,
        currency="GBP",
    )

    with pytest.raises(IntegrityError) as error:
        connection.execute(order)
    assert error.value.orig.diag.constraint_name == "ck_orders_amount_nonnegative"


def test_dispute_rejects_negative_amount(connection, dispute_values):
    dispute = insert(Dispute).values(**{**dispute_values, "amount_minor": -1})

    with pytest.raises(IntegrityError) as error:
        connection.execute(dispute)
    assert error.value.orig.diag.constraint_name == "ck_disputes_amount_nonnegative"


def test_duplicate_revision_for_same_dispute_is_rejected(connection, dispute_values):
    dispute_id = connection.execute(insert(Dispute).returning(Dispute.id), dispute_values).scalar_one()
    draft = insert(ResponseDraft).values(
        merchant_id=dispute_values["merchant_id"],
        dispute_id=dispute_id,
        revision=1,
        body="Draft",
    )
    connection.execute(draft)

    with pytest.raises(IntegrityError) as error:
        connection.execute(draft)
    assert error.value.orig.diag.constraint_name == "uq_response_drafts_dispute_revision"
