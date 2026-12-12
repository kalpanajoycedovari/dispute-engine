import hashlib
import json
from dataclasses import dataclass
from datetime import datetime

from app.evidence import CHECKLISTS

CATEGORICAL_FEATURES = ("reason", "amount_minor_bucket")
NUMERIC_FEATURES = (
    "evidence_count",
    "evidence_share",
    "delivery_confirmed",
    "tracking_present",
    "days_order_to_dispute",
    "days_left_when_responding",
)
FEATURE_COLUMNS = CATEGORICAL_FEATURES + NUMERIC_FEATURES
AMOUNT_BUCKETS = ("under_2500", "2500_to_9999", "10000_to_24999", "25000_or_more")
AMOUNT_THRESHOLDS = (2_500, 10_000, 25_000)
FeatureValues = dict[str, str | int | float | bool]


@dataclass(frozen=True)
class PreResponseFacts:
    reason: str
    amount_minor: int
    evidence_kinds: frozenset[str]
    tracking_available: bool
    order_at: datetime
    dispute_at: datetime
    delivered_at: datetime | None
    response_due_at: datetime
    as_of: datetime


def calculate_features(facts: PreResponseFacts) -> FeatureValues:
    reason = facts.reason if facts.reason in CHECKLISTS else "general"
    checklist = CHECKLISTS[reason]
    evidence_count = len(facts.evidence_kinds.intersection(checklist))
    amount_band = sum(facts.amount_minor >= threshold for threshold in AMOUNT_THRESHOLDS)
    return {
        "reason": reason,
        "amount_minor_bucket": AMOUNT_BUCKETS[amount_band],
        "evidence_count": evidence_count,
        "evidence_share": evidence_count / len(checklist),
        "delivery_confirmed": facts.delivered_at is not None and facts.delivered_at <= facts.as_of,
        "tracking_present": facts.tracking_available,
        "days_order_to_dispute": (facts.dispute_at - facts.order_at).days,
        "days_left_when_responding": max(0, (facts.response_due_at - facts.as_of).days),
    }


def features_hash(features: FeatureValues) -> str:
    payload = json.dumps(features, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()
