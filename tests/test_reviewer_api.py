import logging
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
import stripe
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.orm import Session

import app.main as main
from app.drafting import DraftRequest, TemplateDraftingProvider
from app.models import ApiKey, AuditLog, Dispute, DisputeScore, EvidenceItem, Merchant, ResponseDraft, Submission
from app.reviewer_auth import ReviewerRateLimiter, issue_key

TEST_PEPPER = "reviewer-test-pepper-with-no-production-value"


@pytest.fixture
def api(test_database_engine, monkeypatch):
    monkeypatch.setattr(main.settings, "reviewer_api_key_pepper", SecretStr(TEST_PEPPER))
    monkeypatch.setattr(main.settings, "stripe_secret_key", SecretStr("sk_test_fixture"))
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


def prepare_submission(session):
    merchant, key = reviewer(session)
    row = dispute(session, merchant, datetime.now(UTC) + timedelta(days=1))
    body = TemplateDraftingProvider().draft(DraftRequest(row.reason, 125, "GBP", row.response_due_at, [])).text
    return merchant, key, row, body


def save_revision(client, key, row, body):
    response = client.post(f"/disputes/{row.id}/drafts", headers=bearer(key), json={"text": body})
    assert response.status_code == 201
    return response.json()


def approve(client, key, row, revision):
    return client.post(f"/disputes/{row.id}/drafts/{revision}/approve", headers=bearer(key))


def submit(client, key, row):
    return client.post(f"/disputes/{row.id}/submit", headers=bearer(key))


def test_unchecked_and_old_drafts_cannot_be_approved(api):
    client, session = api
    merchant, key, row, body = prepare_submission(session)
    session.add(ResponseDraft(merchant_id=merchant.id, dispute_id=row.id, revision=1, body=body))
    session.flush()
    assert approve(client, key, row, 1).status_code == 409
    assert save_revision(client, key, row, body)["revision"] == 2
    assert approve(client, key, row, 1).status_code == 409


def test_incomplete_edit_and_edit_after_approval_require_fresh_approval(api):
    client, session = api
    _, key, row, body = prepare_submission(session)
    incomplete = save_revision(client, key, row, "Please review.")
    assert incomplete["grounding_passed"] is False
    assert incomplete["grounding_failures"][0].startswith("incomplete:")
    assert approve(client, key, row, 1).status_code == 409
    assert submit(client, key, row).status_code == 409
    assert save_revision(client, key, row, body)["revision"] == 2
    assert approve(client, key, row, 2).status_code == 200
    assert save_revision(client, key, row, body)["approved_at"] is None
    assert submit(client, key, row).status_code == 409


def test_two_submissions_send_once_and_record_audit(api, monkeypatch):
    client, session = api
    merchant, key, row, body = prepare_submission(session)
    calls = []
    monkeypatch.setattr("app.submission.send_to_stripe", lambda *args: calls.append(args))
    save_revision(client, key, row, body)
    approved = approve(client, key, row, 1)
    assert approved.status_code == 200

    first, second = submit(client, key, row), submit(client, key, row)
    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()
    assert len(calls) == 1
    assert calls[0][2] == {"uncategorized_text": body}
    assert calls[0][3] == first.json()["idempotency_key"]
    audit = session.scalars(select(AuditLog).where(AuditLog.merchant_id == merchant.id).order_by(AuditLog.id)).all()
    assert [event.action for event in audit] == ["approved", "submitted"]
    assert all(event.reviewer_id == approved.json()["approved_by"] for event in audit)


def test_stripe_error_is_persisted_and_retry_reuses_key(api, monkeypatch):
    client, session = api
    merchant, key, row, body = prepare_submission(session)
    calls = []

    def send(*args):
        calls.append(args)
        if len(calls) == 1:
            raise stripe.InvalidRequestError("Private upstream message", None, code="invalid_evidence")

    monkeypatch.setattr("app.submission.send_to_stripe", send)
    save_revision(client, key, row, body)
    assert approve(client, key, row, 1).status_code == 200
    failed = submit(client, key, row)
    assert failed.status_code == 502 and "Private upstream message" not in failed.text
    attempt = session.scalar(select(Submission).where(Submission.merchant_id == merchant.id))
    assert (attempt.status, attempt.error_code) == ("failed", "invalid_evidence")
    assert submit(client, key, row).status_code == 200
    assert calls[0][3] == calls[1][3] == attempt.idempotency_key


def test_deadline_and_foreign_writes_are_blocked(api):
    client, session = api
    merchant, key = reviewer(session)
    other, _ = reviewer(session, "b")
    foreign = dispute(session, other)
    for path in ("drafts", "drafts/1/approve", "submit"):
        assert client.post(f"/disputes/{foreign.id}/{path}", headers=bearer(key), json={"text": "Test"}).status_code == 404
    expired = dispute(session, merchant, datetime.now(UTC) - timedelta(days=1))
    body = TemplateDraftingProvider().draft(DraftRequest(expired.reason, 125, "GBP", expired.response_due_at, [])).text
    save_revision(client, key, expired, body)
    assert approve(client, key, expired, 1).status_code == 200
    assert submit(client, key, expired).status_code == 409
