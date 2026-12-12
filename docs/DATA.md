# Synthetic dispute dataset

This dataset is entirely synthetic. It contains no merchant, customer, or Stripe records. The generator uses Python's seeded random number generator with seed `42` and produces 5,000 rows by default. Disputes are spaced six hours apart from 1 January 2023 UTC, giving each row a distinct time for chronological splitting.

## Features at the point of response

| Field | Assumption |
| --- | --- |
| `reason` | Fraudulent, product not received, product unacceptable, duplicate, and general have sampling weights of 35%, 25%, 15%, 10%, and 15%. |
| `amount_minor_bucket` | Sample one of four GBP bands with weights 32%, 38%, 20%, and 10%, then draw an integer amount uniformly within that band. Bands in pence are 100–2,499, 2,500–9,999, 10,000–24,999, and 25,000–100,000. |
| `delivery_confirmed` | True with probability 42% for product not received and 68% for other reasons. |
| `tracking_present` | True with probability 88% if delivery is confirmed and 52% otherwise. |
| `evidence_count`, `evidence_share` | Use the current evidence assembler checklist for the reason. Product description is available with probability 87%. Shipping date is available with probability 94% if delivery is confirmed and 59% otherwise. A carrier is available for 89% of tracked shipments. Tracking and delivery notes follow their corresponding flags. Duplicate charge ID and explanation are simulated as separately available with probabilities 64% and 55%. Share is the count divided by the checklist length. |
| `days_order_to_dispute` | Uniformly sampled from 3–120 days, inclusive. |
| `days_left_when_responding` | Uniformly sampled from 0–21 days, inclusive, to represent information available when deciding what to submit. |

The CSV retains the raw amount, evidence kinds, tracking availability, and timestamps so training can recompute features using the same code as scoring. It also includes the derived features for inspection, `currency` for context, `dispute_date` for splitting, and `outcome` as the label. In the synthetic snapshot, the response deadline is 21 days after the dispute, delivery is one day before the dispute if confirmed, and the response time is derived from the sampled days left.

## Outcome simulation

Set the amount band index to 0–3 from cheapest to most expensive, and encode the delivery and tracking flags as 0 or 1. Each row gets independent Gaussian noise with mean 0 and standard deviation 0.55. The generator computes:

```text
log_odds = -1.10 + reason_effect - 0.28 * amount_band_index
           + 0.17 * evidence_count + 1.15 * evidence_share
           + 0.70 * delivery_confirmed + 0.40 * tracking_present
           - 0.0018 * days_order_to_dispute + 0.09 * days_left_when_responding
           + noise
p_win = 1 / (1 + exp(-log_odds))
```

Reason effects in the order listed above are −0.60, +0.15, −0.15, +0.25, and 0. The outcome is `won` when a uniform random draw is below `p_win` and `lost` otherwise. The coefficients, class mix, and evidence availability are assumptions. The same process generates every time period.
