import argparse
import sys
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import Settings
from app.reviewer_auth import issue_key, valid_pepper
from app.stripe_webhook import seed_demo_merchant


def main() -> None:
    parser = argparse.ArgumentParser(description="Issue a reviewer key for the demo merchant and print it once.")
    parser.add_argument("--display-name", default="Demo reviewer")
    args = parser.parse_args()
    name = args.display_name.strip()
    if not 0 < len(name) <= 120:
        parser.error("Display name must contain 1–120 characters.")
    settings = Settings()
    pepper = settings.reviewer_api_key_pepper.get_secret_value()
    if not valid_pepper(pepper):
        parser.error("Configure REVIEWER_API_KEY_PEPPER with at least 32 random bytes before issuing a key.")
    engine = create_engine(settings.database_url, hide_parameters=True)
    with Session(engine) as session, session.begin():
        merchant_id = seed_demo_merchant(session.connection())
        key = issue_key(session, merchant_id, name, pepper)
    print(key)


if __name__ == "__main__":
    main()
