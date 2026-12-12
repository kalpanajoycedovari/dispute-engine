import json
import sys
from pathlib import Path

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import Settings
from app.evidence import assemble_dispute_evidence
from app.models import Dispute, EvidenceItem, Merchant


def main() -> None:
    engine = create_engine(Settings().database_url, hide_parameters=True)
    with Session(engine) as session:
        merchant_ids = session.scalars(select(Merchant.id).order_by(Merchant.id)).all()
        for merchant_id in merchant_ids:
            has_evidence = select(EvidenceItem.id).where(
                EvidenceItem.merchant_id == merchant_id, EvidenceItem.dispute_id == Dispute.id,
            ).exists()
            dispute_ids = session.scalars(
                select(Dispute.id).where(Dispute.merchant_id == merchant_id, ~has_evidence).order_by(Dispute.id)
            ).all()
            for dispute_id in dispute_ids:
                reason, evidence, missing = assemble_dispute_evidence(
                    session, merchant_id=merchant_id, dispute_id=dispute_id,
                )
                session.commit()
                print(json.dumps({
                    "dispute_id": dispute_id,
                    "reason": reason,
                    "evidence_count": len(evidence),
                    "missing_items": missing,
                }))


if __name__ == "__main__":
    main()
