from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd
from sklearn.calibration import CalibratedClassifierCV
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.features import FEATURE_COLUMNS, FeatureValues, PreResponseFacts, calculate_features, features_hash
from app.models import Dispute, DisputeScore, EvidenceItem, Order
from ml.model_io import load_model_artifact

DEFAULT_MODEL_PATH = Path("models/win-probability-v0.1.0.joblib")


def build_dispute_features(session: Session, dispute: Dispute, as_of: datetime) -> FeatureValues | None:
    if (
        dispute.order_id is None
        or dispute.currency != "GBP"
        or dispute.status not in {"needs_response", "warning_needs_response"}
        or dispute.last_stripe_event_at is None
        or dispute.response_due_at is None
        or dispute.last_stripe_event_at > as_of
    ):
        return None

    order = session.scalar(select(Order).where(Order.merchant_id == dispute.merchant_id, Order.id == dispute.order_id))
    if order is None or order.fulfilled_at is None or order.fulfilled_at > dispute.last_stripe_event_at:
        return None

    evidence_kinds = frozenset(session.scalars(
        select(EvidenceItem.kind).where(
            EvidenceItem.merchant_id == dispute.merchant_id,
            EvidenceItem.dispute_id == dispute.id,
            func.btrim(EvidenceItem.content) != "",
        )
    ))
    features = calculate_features(PreResponseFacts(
        reason=dispute.reason,
        amount_minor=dispute.amount_minor,
        evidence_kinds=evidence_kinds,
        tracking_available=bool((order.tracking_number or "").strip()),
        order_at=order.fulfilled_at,
        dispute_at=dispute.last_stripe_event_at,
        delivered_at=order.delivered_at,
        response_due_at=dispute.response_due_at,
        as_of=as_of,
    ))
    return features if features["evidence_count"] else None


@dataclass(frozen=True)
class ScoreResult:
    reason: str
    model_version: str
    win_probability: float | None


@dataclass(frozen=True)
class DisputeScorer:
    model: CalibratedClassifierCV
    version: str

    @classmethod
    def from_path(cls, path: Path = DEFAULT_MODEL_PATH) -> "DisputeScorer":
        model, metadata = load_model_artifact(path)
        version = metadata.get("version")
        if not isinstance(version, str) or not version or metadata.get("features") != list(FEATURE_COLUMNS):
            raise ValueError("Model metadata does not match the scoring feature schema.")
        return cls(model, version)

    def score_dispute(
        self, session: Session, *, merchant_id: int, dispute_id: int, as_of: datetime | None = None,
    ) -> ScoreResult:
        as_of = datetime.now(UTC) if as_of is None else as_of
        dispute = session.scalar(select(Dispute).where(Dispute.merchant_id == merchant_id, Dispute.id == dispute_id))
        if dispute is None:
            raise LookupError("Dispute not found for merchant")

        features = build_dispute_features(session, dispute, as_of)
        if features is None:
            return ScoreResult(dispute.reason, self.version, None)

        probability = float(self.model.predict_proba(pd.DataFrame([features], columns=FEATURE_COLUMNS))[0, 1])
        session.add(DisputeScore(
            merchant_id=merchant_id,
            dispute_id=dispute_id,
            model_version=self.version,
            win_probability=probability,
            scored_at=as_of,
            features_hash=features_hash(features),
        ))
        return ScoreResult(dispute.reason, self.version, probability)
