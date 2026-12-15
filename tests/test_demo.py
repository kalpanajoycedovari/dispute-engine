import re
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import demo_data, main
from app.config import Settings
from app.models import AuditLog, Dispute, DisputeScore, EvidenceItem, Merchant, ResponseDraft, Submission


@pytest.mark.parametrize("variable", ["STRIPE_SECRET_KEY", "STRIPE_WEBHOOK_SECRET", "STRIPE_API_KEY"])
def test_demo_settings_reject_any_stripe_credential(monkeypatch, variable):
    for name in ("STRIPE_SECRET_KEY", "STRIPE_WEBHOOK_SECRET", "STRIPE_API_KEY"):
        monkeypatch.setenv(name, "placeholder" if name == variable else "")
    monkeypatch.setenv("DEMO_MODE", "true")
    with pytest.raises(ValidationError, match="Stripe credentials must be unset"):
        Settings(_env_file=None)


@pytest.fixture
def demo(monkeypatch, test_database_engine):
    for name in ("stripe_secret_key", "stripe_api_key", "stripe_webhook_secret"):
        monkeypatch.setattr(main.settings, name, SecretStr(""))
    monkeypatch.setattr(main.settings, "demo_mode", True)
    monkeypatch.setattr(main, "engine", test_database_engine)
    with TestClient(main.app) as client:
        yield client, main.app.state.demo_identity[0]


def test_demo_seed_is_idempotent_and_uses_services(demo, test_database_engine):
    _, merchant_id = demo
    with Session(test_database_engine) as session, session.begin():
        assert demo_data.seed_demo(session)[0] == merchant_id
        assert session.scalar(select(func.count(Dispute.id)).where(Dispute.merchant_id == merchant_id)) == 8
        assert session.scalar(select(func.count(ResponseDraft.id)).where(ResponseDraft.merchant_id == merchant_id)) == 8
        assert session.scalar(select(func.count(DisputeScore.id)).where(DisputeScore.merchant_id == merchant_id)) == 7
        assert session.scalar(select(func.count(EvidenceItem.id)).where(EvidenceItem.merchant_id == merchant_id)) > 0


def test_deadline_order_and_display_amounts(demo, test_database_engine):
    client, merchant_id = demo
    with Session(test_database_engine) as session:
        expected = list(session.scalars(select(Dispute.id).where(Dispute.merchant_id == merchant_id)
                                       .order_by(Dispute.response_due_at, Dispute.id)))
    response = client.get("/demo")
    assert response.status_code == 200
    assert [int(case) for case in re.findall(r'<a href="/demo/disputes/(\d+)">', response.text)] == expected
    assert "£1.00" in response.text
    assert "Urgent" in response.text
    assert "Insufficient data" in response.text


def test_demo_cannot_read_another_merchant(demo, test_database_engine):
    client, _ = demo
    with Session(test_database_engine) as session, session.begin():
        merchant = Merchant(stripe_account_id="acct_outside_recruiter_demo")
        session.add(merchant)
        session.flush()
        dispute = Dispute(merchant_id=merchant.id, stripe_dispute_id="recruiter_demo_other_merchant",
                          amount_minor=99999, currency="GBP", reason="general", status="needs_response")
        session.add(dispute)
        session.flush()
        case_id = dispute.id
    assert client.get(f"/demo/disputes/{case_id}").status_code == 404
    assert "£999.99" not in client.get("/demo").text


def test_approve_then_submit_simulates_without_stripe(demo, test_database_engine, monkeypatch):
    client, merchant_id = demo

    def no_stripe(*args, **kwargs):
        pytest.fail("Demo called Stripe")

    monkeypatch.setattr("app.submission.send_to_stripe", no_stripe)
    with Session(test_database_engine) as session:
        dispute_id = session.scalar(select(Dispute.id).where(
            Dispute.merchant_id == merchant_id, Dispute.stripe_dispute_id == "recruiter_demo_case_1",
        ))
    url = f"/demo/disputes/{dispute_id}"
    page = client.get(url)
    assert "Grounding passed" in page.text and "Completeness passed" in page.text
    assert "v0.1.0" in page.text
    token = client.cookies["demo_csrf"]
    data = {"csrf_token": token}
    assert client.post(f"{url}/submit", data=data).status_code == 409
    assert client.post(f"{url}/approve/1", data=data).status_code == 200
    response = client.post(f"{url}/submit", data=data)
    assert response.status_code == 200
    assert "Simulated - demo mode" in response.text
    assert "Submitted." in response.text
    assert client.post(f"{url}/submit", data=data).status_code == 200
    with Session(test_database_engine) as session, session.begin():
        assert session.scalar(select(func.count(Submission.id)).where(
            Submission.merchant_id == merchant_id, Submission.status == "simulated",
        )) == 1
        assert list(session.scalars(select(AuditLog.action).where(
            AuditLog.merchant_id == merchant_id,
        ).order_by(AuditLog.id))) == ["approved", "submitted"]
        demo_data.resolve_demo_submissions(session, merchant_id, datetime.now(UTC) + timedelta(seconds=5))
    result = client.get(url)
    assert "Simulated - demo mode" in result.text
    assert "Outcome: <strong>Won" in result.text or "Outcome: <strong>Lost" in result.text


def test_disabled_demo_rejects_get_and_posts(monkeypatch):
    monkeypatch.setattr(main.settings, "demo_mode", False)
    with TestClient(main.app) as client:
        assert client.get("/").status_code == 200
        assert client.get("/demo").status_code == 404
        assert client.post("/demo/disputes/1/approve/1").status_code == 404
        assert client.post("/demo/disputes/1/submit").status_code == 404


def test_demo_webhook_is_disabled_and_posts_require_csrf(demo):
    client, _ = demo
    assert client.post("/webhooks/stripe", json={"livemode": False}).status_code == 404
    assert client.post("/demo/disputes/1/approve/1").status_code == 403
    assert client.post("/demo/disputes/1/submit").status_code == 403


def test_demo_post_limit_applies_per_ip(demo):
    client, _ = demo
    for _ in range(60):
        assert client.post("/demo/disputes/1/submit").status_code == 403
    assert client.post("/demo/disputes/1/submit").status_code == 429
    client.headers["X-Forwarded-For"] = "203.0.113.4"
    assert client.post("/demo/disputes/1/submit").status_code == 429


@pytest.mark.parametrize("path", ["/", "/demo", "/assets/demo.css"])
def test_demo_security_headers(demo, path):
    client, _ = demo
    response = client.get(path)
    assert response.status_code == 200
    assert "frame-ancestors 'none'" in response.headers["Content-Security-Policy"]
    assert "'unsafe-inline'" not in response.headers["Content-Security-Policy"]
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["Referrer-Policy"] == "no-referrer"
    if path in {"/", "/demo"}:
        assert "Demo with synthetic data - no real payments or customers" in response.text
