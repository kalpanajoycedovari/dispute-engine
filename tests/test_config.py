import pytest
from pydantic import ValidationError

from app.config import Settings


@pytest.mark.parametrize("variable", ["STRIPE_SECRET_KEY", "STRIPE_API_KEY"])
def test_live_stripe_key_rejected(monkeypatch, variable):
    monkeypatch.setenv(variable, "sk_live_placeholder")
    with pytest.raises(ValidationError, match="Live Stripe keys are not allowed"):
        Settings(_env_file=None)


def test_test_mode_key_allowed(monkeypatch):
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_placeholder")
    monkeypatch.setenv("STRIPE_API_KEY", "")
    assert Settings(_env_file=None).stripe_secret_key.get_secret_value() == "sk_test_placeholder"
