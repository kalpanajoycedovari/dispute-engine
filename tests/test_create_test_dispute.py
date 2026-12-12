import subprocess
import sys
from pathlib import Path


def test_dispute_script_rejects_live_key(monkeypatch):
    fake_key = "sk_live_test_fixture"
    monkeypatch.setenv("STRIPE_SECRET_KEY", fake_key)
    script = Path(__file__).resolve().parents[1] / "scripts" / "create_test_dispute.py"
    result = subprocess.run([sys.executable, str(script)], capture_output=True, text=True, check=False)

    assert result.returncode == 1
    assert result.stdout == ""
    assert "must start with sk_test_" in result.stderr
    assert fake_key not in result.stderr
