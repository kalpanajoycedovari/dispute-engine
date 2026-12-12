import argparse
import math
from datetime import UTC, datetime, timedelta
from pathlib import Path
from random import Random

import pandas as pd

from app.evidence import CHECKLISTS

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
    (100, 2_499, "under_2500"),
    (2_500, 9_999, "2500_to_9999"),
    (10_000, 24_999, "10000_to_24999"),
    (25_000, 100_000, "25000_or_more"),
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
        minimum, maximum, bucket = AMOUNT_BANDS[band]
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
        checklist = CHECKLISTS[reason]
        evidence_count = sum(available[field] for field in checklist)
        evidence_share = evidence_count / len(checklist)
        order_age = rng.randint(3, 120)
        days_left = rng.randint(0, 21)

        log_odds = (
            -1.10 + REASON_EFFECTS[reason] - 0.28 * band + 0.17 * evidence_count
            + 1.15 * evidence_share + 0.70 * delivery + 0.40 * tracking
            - 0.0018 * order_age + 0.09 * days_left + rng.gauss(0, 0.55)
        )
        win_probability = 1 / (1 + math.exp(-log_odds))
        disputes.append({
            "dispute_date": start + timedelta(hours=6 * index),
            "reason": reason,
            "amount_minor": amount_minor,
            "currency": "GBP",
            "amount_minor_bucket": bucket,
            "evidence_count": evidence_count,
            "evidence_share": evidence_share,
            "delivery_confirmed": delivery,
            "tracking_present": tracking,
            "days_order_to_dispute": order_age,
            "days_left_when_responding": days_left,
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
