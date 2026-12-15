import logging
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.orm import Session

import app.main as main
from app.models import ApiKey, Dispute, DisputeScore, EvidenceItem, Merchant, ResponseDraft
from app.reviewer_auth import ReviewerRateLimiter, issue_key

TEST_PEPPER = "reviewer-test-pepper-with-no-production-value"


@pytest.fixture
def api(test_database_engine, monkeypatch):
    monkeypatch.setattr(main.settings, "reviewer_api_key_pepper", SecretStr(TEST_PEPPER))
    monkeypatch.setattr(main, "reviewer_rate_limiter", ReviewerRateLimiter())
    with test_database_engine.connect() as connection, Session(connection) as setup:
        def read_session():
            with Session(connection) as session:
                yield session

        monkeypatch.setitem(main.app.dependency_overrides, main.reviewer_session, read_session)
        with TestClient(main.app) as client:
            yield client, setup


def reviewer(session, label="a"):
    merchant = Merchant(stripe_account_id=f"acct_reviewer_{label}")
    session.add(merchant)
    session.flush()
    key = issue_key(session, merchant.id, "Test reviewer", TEST_PEPPER)
    return merchant, key


def dispute(session, merchant, due_at=None):
    row = Dispute(merchant_id=merchant.id, stripe_dispute_id=f"du_review_{uuid4().hex}",
                  reason="fraudulent", amount_minor=125, currency="GBP", status="needs_response",
                  response_due_at=due_at)
    session.add(row)
    session.flush()
    return row


def bearer(key):
    return {"Authorization": f"Bearer {key}"}


@pytest.mark.parametrize("path", ["/disputes", "/disputes/1"])
def test_missing_key_returns_401(api, path):
    client, _ = api
    response = client.get(path)
    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"


def test_wrong_and_revoked_keys_return_401(api):
    client, session = api
    merchant, key = reviewer(session)
    prefix, secret = key.split(".")
    wrong_key = f"{prefix}.{'A' if secret[0] != 'A' else 'B'}{secret[1:]}"
    assert client.get("/disputes", headers=bearer(wrong_key)).status_code == 401
    record = session.scalar(select(ApiKey).where(ApiKey.merchant_id == merchant.id, ApiKey.key_prefix == prefix))
    assert key not in record.key_hash
    record.revoked_at = datetime.now(UTC)
    session.flush()
    assert client.get("/disputes", headers=bearer(key)).status_code == 401


def test_other_merchants_dispute_returns_404(api):
    client, session = api
    _, key = reviewer(session)
    other, _ = reviewer(session, "b")
    row = dispute(session, other)
    assert client.get(f"/disputes/{row.id}", headers=bearer(key)).status_code == 404
    assert client.get("/disputes", headers=bearer(key)).json()["items"] == []


def test_sorted_pagination_and_rounded_latest_probability(api):
    client, session = api
    merchant, key = reviewer(session)
    now = datetime.now(UTC)
    late = dispute(session, merchant, now + timedelta(days=3))
    early = dispute(session, merchant, now + timedelta(days=1))
    tied = dispute(session, merchant, early.response_due_at)
    undated = dispute(session, merchant)
    for value, scored_at in [(0.1, now - timedelta(days=1)), (0.845, now)]:
        session.add(DisputeScore(merchant_id=merchant.id, dispute_id=early.id, model_version="test",
                                 win_probability=value, features_hash="fixture", scored_at=scored_at))
    session.flush()

    page = client.get("/disputes", params={"limit": 1}, headers=bearer(key)).json()
    assert [item["id"] for item in page["items"]] == [early.id]
    assert page["items"][0]["win_probability"] == 85
    remaining = client.get("/disputes", params={"cursor": page["next_cursor"]}, headers=bearer(key)).json()
    assert [item["id"] for item in remaining["items"]] == [tied.id, late.id, undated.id]
    assert remaining["items"][0]["win_probability"] == "insufficient data"
    assert remaining["next_cursor"] is None


def test_detail_includes_evidence_and_latest_draft(api):
    client, session = api
    merchant, key = reviewer(session)
    row = dispute(session, merchant)
    session.add(EvidenceItem(merchant_id=merchant.id, dispute_id=row.id, kind="product_description",
                             source_ref="fixture", content="Synthetic widget"))
    for revision in (1, 2):
        session.add(ResponseDraft(merchant_id=merchant.id, dispute_id=row.id, revision=revision,
                                  body=f"Synthetic revision {revision}", grounding_passed=True))
    session.flush()
    detail = client.get(f"/disputes/{row.id}", headers=bearer(key)).json()
    assert detail["evidence_items"][0]["content"] == "Synthetic widget"
    assert "product description" not in detail["missing_evidence"]
    assert detail["latest_draft"]["revision"] == 2
    assert detail["latest_draft"]["text"] == "Synthetic revision 2"


def test_rate_limit_is_per_key(api):
    client, session = api
    merchant, key = reviewer(session)
    second = issue_key(session, merchant.id, "Second test reviewer", TEST_PEPPER)
    for _ in range(60):
        assert client.get("/disputes", headers=bearer(key)).status_code == 200
    limited = client.get("/disputes", headers=bearer(key))
    assert limited.status_code == 429
    assert int(limited.headers["Retry-After"]) > 0
    assert client.get("/disputes", headers=bearer(second)).status_code == 200


def test_request_key_is_absent_from_logs(api, caplog):
    client, session = api
    _, key = reviewer(session)
    with caplog.at_level(logging.DEBUG):
        assert client.get("/disputes", headers=bearer(key)).status_code == 200
    assert key not in caplog.text
