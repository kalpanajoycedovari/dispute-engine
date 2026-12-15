import argparse
import json
import os
import sys
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import Settings
from app.reviewer_auth import authenticate_key
from app.submission import submit_dispute

OUTCOME_PHRASES = {"win": "winning_evidence", "lose": "losing_evidence"}


def main() -> None:
    parser = argparse.ArgumentParser(description="Submit an approved dispute and simulate the Stripe sandbox outcome.")
    parser.add_argument("--dispute-id", type=int, required=True)
    parser.add_argument("--outcome", choices=OUTCOME_PHRASES, required=True)
    args = parser.parse_args()
    if not 0 < args.dispute_id < 2**63:
        parser.error("Dispute ID must be a positive integer in the database ID range.")
    settings = Settings()
    stripe_key = settings.stripe_secret_key.get_secret_value()
    if not stripe_key.startswith("sk_test_"):
        parser.error("A Stripe test-mode key is required.")
    engine = create_engine(settings.database_url, hide_parameters=True)
    with Session(engine) as session:
        reviewer = authenticate_key(session, os.environ.get("REVIEWER_API_KEY", ""),
                                    settings.reviewer_api_key_pepper.get_secret_value())
        if reviewer is None:
            parser.error("Set REVIEWER_API_KEY to an active reviewer key.")
        try:
            result = submit_dispute(session, reviewer, args.dispute_id, stripe_key, test_phrase=OUTCOME_PHRASES[args.outcome])
        except HTTPException as error:
            parser.exit(1, f"Submission failed ({error.status_code}): {error.detail}\n")
    print(json.dumps(result))


if __name__ == "__main__":
    main()
