import argparse
import json
import sys
from pathlib import Path

import httpx
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import Settings
from app.drafting import TemplateDraftingProvider, draft_dispute
from app.models import Dispute, DisputeScore, Merchant
from app.ollama_drafting import OllamaDraftingProvider


def main() -> None:
    parser = argparse.ArgumentParser(description="Draft responses for scored disputes.")
    parser.add_argument("--provider", choices=("template", "ollama"), default="template")
    args = parser.parse_args()
    engine = create_engine(Settings().database_url, hide_parameters=True)
    with httpx.Client(trust_env=False) as client, Session(engine) as session:
        provider = OllamaDraftingProvider(client) if args.provider == "ollama" else TemplateDraftingProvider()
        for merchant_id in session.scalars(select(Merchant.id).order_by(Merchant.id)).all():
            has_score = select(DisputeScore.id).where(
                DisputeScore.merchant_id == merchant_id, DisputeScore.dispute_id == Dispute.id,
            ).exists()
            dispute_ids = session.scalars(
                select(Dispute.id).where(Dispute.merchant_id == merchant_id, has_score).order_by(Dispute.id)
            ).all()
            for dispute_id in dispute_ids:
                draft = draft_dispute(session, merchant_id=merchant_id, dispute_id=dispute_id, provider=provider)
                output = {
                    "dispute_id": dispute_id,
                    "revision": draft.revision,
                    "grounding_passed": "yes" if draft.grounding_passed else "no",
                    "first_three_lines": draft.body.splitlines()[:3],
                }
                if draft.fallback_reason:
                    output["fallback_reason"] = draft.fallback_reason
                session.commit()
                print(json.dumps(output))


if __name__ == "__main__":
    main()
