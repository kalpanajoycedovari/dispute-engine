import re
from pathlib import Path

import yaml


def test_stripe_cli_uses_a_pinned_image_tag():
    compose_file = Path(__file__).resolve().parents[1] / "docker-compose.yml"
    compose = yaml.safe_load(compose_file.read_text(encoding="utf-8"))
    image = compose["services"]["stripe-cli"]["image"]

    assert re.fullmatch(r"stripe/stripe-cli:v\d+\.\d+\.\d+", image)
