import argparse
import math
from datetime import UTC, datetime, timedelta
from pathlib import Path
from random import Random

import pandas as pd

from app.features import AMOUNT_THRESHOLDS, PreResponseFacts, calculate_features

DEFAULT_DATASET = Path("data/synthetic_disputes.csv")
DEFAULT_SEED = 42
REASON_EFFECTS = {
    "fraudulent": -0.60,
    "product_not_received": 0.15,
    "product_unacceptable": -0.15,
    "duplicate": 0.25,
    "general": 0.00,
}
AMOUNT_BANDS = (
    (100, AMOUNT_THRESHOLDS[0] - 1),
    (AMOUNT_THRESHOLDS[0], AMOUNT_THRESHOLDS[1] - 1),
    (AMOUNT_THRESHOLDS[1], AMOUNT_THRESHOLDS[2] - 1),
    (AMOUNT_THRESHOLDS[2], 100_000),
)


def generate_dataset(rows: int = 5_000, seed: int = DEFAULT_SEED) -> pd.DataFrame:
    if rows < 1:
        raise ValueError("The dataset must contain at least one dispute.")
    rng = Random(seed)
    start = datetime(2023, 1, 1, tzinfo=UTC)
    disputes = []
    for index in range(rows):
        reason = rng.choices(tuple(REASON_EFFECTS), weights=(35, 25, 15, 10, 15))[0]
        band = rng.choices(range(len(AMOUNT_BANDS)), weights=(32, 38, 20, 10))[0]
        minimum, maximum = AMOUNT_BANDS[band]
        amount_minor = rng.randint(minimum, maximum)
        delivery = rng.random() < (0.42 if reason == "product_not_received" else 0.68)
        tracking = rng.random() < (0.88 if delivery else 0.52)
        available = {
            "product_description": rng.random() < 0.87,
            "shipping_date": rng.random() < (0.94 if delivery else 0.59),
            "shipping_carrier": tracking and rng.random() < 0.89,
            "shipping_tracking_number": tracking,
            "uncategorized_text": delivery,
            "duplicate_charge_id": rng.random() < 0.64,
            "duplicate_charge_explanation": rng.random() < 0.55,
        }
        order_age = rng.randint(3, 120)
        days_left = rng.randint(0, 21)
        dispute_at = start + timedelta(hours=6 * index)
        evidence_kinds = frozenset(field for field, present in available.items() if present)
        facts = PreResponseFacts(
            reason=reason,
            amount_minor=amount_minor,
            evidence_kinds=evidence_kinds,
            tracking_available=tracking,
            order_at=dispute_at - timedelta(days=order_age),
            dispute_at=dispute_at,
            delivered_at=dispute_at - timedelta(days=1) if delivery else None,
            response_due_at=dispute_at + timedelta(days=21),
            as_of=dispute_at + timedelta(days=21 - days_left),
        )
        features = calculate_features(facts)

        log_odds = (
            -1.10 + REASON_EFFECTS[reason] - 0.28 * band + 0.17 * features["evidence_count"]
            + 1.15 * features["evidence_share"] + 0.70 * features["delivery_confirmed"]
            + 0.40 * features["tracking_present"] - 0.0018 * features["days_order_to_dispute"]
            + 0.09 * features["days_left_when_responding"] + rng.gauss(0, 0.55)
        )
        win_probability = 1 / (1 + math.exp(-log_odds))
        disputes.append({
            "dispute_date": facts.dispute_at,
            "amount_minor": amount_minor,
            "currency": "GBP",
            "order_date": facts.order_at,
            "delivered_at": facts.delivered_at,
            "response_due_at": facts.response_due_at,
            "responding_at": facts.as_of,
            "evidence_kinds": "|".join(sorted(evidence_kinds)),
            "tracking_available": facts.tracking_available,
            **features,
            "outcome": "won" if rng.random() < win_probability else "lost",
        })
    return pd.DataFrame(disputes)


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate synthetic historical disputes.")
    parser.add_argument("--output", type=Path, default=DEFAULT_DATASET)
    parser.add_argument("--rows", type=int, default=5_000)
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    args = parser.parse_args()
    dataset = generate_dataset(args.rows, args.seed)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    dataset.to_csv(args.output, index=False)
    print(f"Wrote {len(dataset)} synthetic disputes to {args.output} (seed {args.seed}).")


if __name__ == "__main__":
    main()
