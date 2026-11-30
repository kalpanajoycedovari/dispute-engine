from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

import app.main as main


def test_health_checks_database(monkeypatch, test_database_engine):
    monkeypatch.setattr(main, "engine", test_database_engine)
    with TestClient(main.app) as client:
        response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_health_when_database_unavailable(monkeypatch):
    def unavailable():
        raise OperationalError(None, None, Exception("connection failed"))

    monkeypatch.setattr(main.engine, "connect", unavailable)
    with TestClient(main.app) as client:
        response = client.get("/health")
    assert response.status_code == 503
    assert response.json() == {"detail": "Database unavailable"}
