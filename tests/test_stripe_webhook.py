import hashlib
import hmac
import json
from datetime import UTC, datetime
from time import time

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import delete, insert, select

import app.main as main
from app.models import Dispute, Merchant, Order, ProcessedEvent
from app.stripe_webhook import DEMO_STRIPE_ACCOUNT_ID, seed_demo_merchant

TEST_SIGNING_SECRET = "whsec_test_fixture"
DEMO_MERCHANT = select(Merchant.id).where(Merchant.stripe_account_id == DEMO_STRIPE_ACCOUNT_ID)
DISPUTE_CREATED = 1_760_000_000
RESPONSE_DUE = DISPUTE_CREATED + 604_800
PAYMENT_INTENT_ID = "pi_test_order"


@pytest.fixture
def client(monkeypatch, test_database_engine):
    monkeypatch.setattr(main, "engine", test_database_engine)
    monkeypatch.setattr(main.settings, "stripe_webhook_secret", SecretStr(TEST_SIGNING_SECRET))
    with TestClient(main.app) as client:
        yield client

    with test_database_engine.begin() as connection:
        merchant_id = DEMO_MERCHANT.scalar_subquery()
        connection.execute(delete(ProcessedEvent).where(ProcessedEvent.merchant_id == merchant_id))
        connection.execute(delete(Dispute).where(Dispute.merchant_id == merchant_id))
        connection.execute(delete(Order).where(Order.merchant_id == merchant_id))
        connection.execute(delete(Merchant).where(Merchant.stripe_account_id == DEMO_STRIPE_ACCOUNT_ID))


@pytest.fixture
def other_merchant(test_database_engine):
    with test_database_engine.begin() as connection:
        merchant_id = connection.execute(
            insert(Merchant).values(stripe_account_id="acct_test_other").returning(Merchant.id)
        ).scalar_one()
    yield merchant_id
    with test_database_engine.begin() as connection:
        connection.execute(delete(Order).where(Order.merchant_id == merchant_id))
        connection.execute(delete(Merchant).where(Merchant.id == merchant_id))


def create_order(connection, merchant_id):
    return connection.execute(
        insert(Order)
        .values(merchant_id=merchant_id, stripe_payment_id=PAYMENT_INTENT_ID, amount_minor=1099, currency="GBP")
        .returning(Order.id)
    ).scalar_one()


def dispute_event(event_id, kind="created", created=DISPUTE_CREATED, status="needs_response", livemode=False):
    return {
        "id": event_id,
        "object": "event",
        "type": f"charge.dispute.{kind}",
        "created": created,
        "livemode": livemode,
        "data": {
            "object": {
                "id": "dp_test",
                "object": "dispute",
                "amount": 1099,
                "currency": "gbp",
                "reason": "fraudulent",
                "status": status,
                "payment_intent": PAYMENT_INTENT_ID,
                "evidence_details": {"due_by": RESPONSE_DUE},
                "evidence": {"customer_email_address": "synthetic@example.invalid"},
            }
        },
    }


def send(client, event, signing_secret=TEST_SIGNING_SECRET):
    body = json.dumps(event, indent=2).encode()
    headers = {"Content-Type": "application/json"}
    if signing_secret is not None:
        timestamp = int(time())
        digest = hmac.new(signing_secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256).hexdigest()
        headers["Stripe-Signature"] = f"t={timestamp},v1={digest}"
    return client.post("/webhooks/stripe", content=body, headers=headers)


def stored_rows(engine):
    with engine.connect() as connection:
        merchant_id = connection.execute(DEMO_MERCHANT).scalar_one_or_none()
        disputes = connection.execute(select(Dispute).where(Dispute.merchant_id == merchant_id)).mappings().all()
        event_ids = connection.execute(
            select(ProcessedEvent.stripe_event_id).where(ProcessedEvent.merchant_id == merchant_id)
        ).scalars().all()
    return disputes, set(event_ids)


def test_signed_dispute_is_stored(client, test_database_engine):
    assert send(client, dispute_event("evt_created")).status_code == 200

    disputes, event_ids = stored_rows(test_database_engine)
    assert event_ids == {"evt_created"}
    dispute, = disputes
    assert dispute.stripe_dispute_id == "dp_test"
    assert (dispute.amount_minor, dispute.currency) == (1099, "GBP")
    assert dispute.response_due_at == datetime.fromtimestamp(RESPONSE_DUE, UTC)
    assert dispute.last_stripe_event_at == datetime.fromtimestamp(DISPUTE_CREATED, UTC)


@pytest.mark.parametrize("payment_intent", [PAYMENT_INTENT_ID, {"id": PAYMENT_INTENT_ID}])
def test_dispute_links_to_the_matching_order(client, test_database_engine, payment_intent):
    with test_database_engine.begin() as connection:
        order_id = create_order(connection, seed_demo_merchant(connection))
    event = dispute_event("evt_matching_order")
    event["data"]["object"]["payment_intent"] = payment_intent

    assert send(client, event).status_code == 200
    disputes, _ = stored_rows(test_database_engine)
    dispute, = disputes
    assert dispute.order_id == order_id


def test_dispute_without_matching_order_is_stored_unlinked(client, test_database_engine, caplog):
    assert send(client, dispute_event("evt_missing_order")).status_code == 200

    disputes, _ = stored_rows(test_database_engine)
    dispute, = disputes
    assert dispute.order_id is None
    assert "No matching order for dispute_id=dp_test" in caplog.messages


def test_dispute_cannot_link_to_another_merchants_order(client, test_database_engine, other_merchant):
    with test_database_engine.begin() as connection:
        create_order(connection, other_merchant)

    assert send(client, dispute_event("evt_other_merchant_order")).status_code == 200
    disputes, _ = stored_rows(test_database_engine)
    dispute, = disputes
    assert dispute.order_id is None


def test_duplicate_delivery_keeps_one_event_and_one_dispute(client, test_database_engine):
    event = dispute_event("evt_duplicate")
    assert send(client, event).status_code == 200
    assert send(client, event).status_code == 200

    disputes, event_ids = stored_rows(test_database_engine)
    assert len(disputes) == 1
    assert event_ids == {"evt_duplicate"}


@pytest.mark.parametrize("signing_secret", ["wrong-secret", None])
def test_bad_or_missing_signature_stores_nothing(client, test_database_engine, signing_secret):
    assert send(client, dispute_event("evt_unsigned"), signing_secret).status_code == 400
    assert stored_rows(test_database_engine) == ([], set())


def test_live_event_stores_nothing(client, test_database_engine):
    assert send(client, dispute_event("evt_live", livemode=True)).status_code == 400
    assert stored_rows(test_database_engine) == ([], set())


def test_older_update_cannot_overwrite_a_newer_close(client, test_database_engine):
    assert send(client, dispute_event("evt_created")).status_code == 200
    closed = dispute_event("evt_closed", "closed", created=DISPUTE_CREATED + 2, status="won")
    older = dispute_event("evt_updated", "updated", created=DISPUTE_CREATED + 1, status="under_review")
    assert send(client, closed).status_code == 200
    assert send(client, older).status_code == 200

    disputes, event_ids = stored_rows(test_database_engine)
    dispute, = disputes
    assert dispute.status == "won"
    assert dispute.outcome == "won"
    assert dispute.last_stripe_event_at == datetime.fromtimestamp(closed["created"], UTC)
    assert event_ids == {"evt_created", "evt_closed", "evt_updated"}


def test_unrelated_event_is_recorded_without_creating_a_dispute(client, test_database_engine):
    event = {"id": "evt_unrelated", "object": "event", "type": "charge.succeeded", "livemode": False}
    assert send(client, event).status_code == 200
    assert stored_rows(test_database_engine) == ([], {"evt_unrelated"})


def test_rejected_dispute_rolls_back_the_event_claim(client, test_database_engine):
    event = dispute_event("evt_bad_dispute")
    event["data"]["object"]["amount"] = 10.99
    assert send(client, event).status_code == 400
    assert stored_rows(test_database_engine) == ([], set())
