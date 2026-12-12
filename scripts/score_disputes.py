import argparse
import json
import sys
from pathlib import Path

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import Settings
from app.models import Dispute, Merchant
from app.scoring import DEFAULT_MODEL_PATH, DisputeScorer


def main() -> None:
    parser = argparse.ArgumentParser(description="Score stored disputes and append score history.")
    parser.add_argument("--model", type=Path, default=DEFAULT_MODEL_PATH)
    args = parser.parse_args()
    scorer = DisputeScorer.from_path(args.model)
    engine = create_engine(Settings().database_url, hide_parameters=True)
    with Session(engine) as session:
        for merchant_id in session.scalars(select(Merchant.id).order_by(Merchant.id)).all():
            dispute_ids = session.scalars(
                select(Dispute.id).where(Dispute.merchant_id == merchant_id).order_by(Dispute.id)
            ).all()
            for dispute_id in dispute_ids:
                result = scorer.score_dispute(session, merchant_id=merchant_id, dispute_id=dispute_id)
                session.commit()
                probability = result.win_probability
                print(json.dumps({
                    "dispute_id": dispute_id,
                    "reason": result.reason,
                    "win_probability": probability if probability is not None else "insufficient data",
                    "model_version": result.model_version,
                }))


if __name__ == "__main__":
    main()
