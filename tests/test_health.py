from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

from app.main import app, engine


def test_health_checks_database():
    with TestClient(app) as client:
        response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_health_when_database_unavailable(monkeypatch):
    def unavailable():
        raise OperationalError(None, None, Exception("connection failed"))

    monkeypatch.setattr(engine, "connect", unavailable)
    with TestClient(app) as client:
        response = client.get("/health")
    assert response.status_code == 503
    assert response.json() == {"detail": "Database unavailable"}
