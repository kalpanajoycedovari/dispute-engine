# Chargeback recovery engine · v0.1 design

## Problem and customer

Small e-commerce merchants using Stripe can lose the disputed payment, the cost of fulfilling the order, and dispute fees. Reviewing cases and gathering evidence takes staff time. Missing a response deadline or submitting incomplete evidence can reduce the chance of recovering funds.

## MVP

- Receive signed Stripe test-mode dispute webhooks, store disputes, and track the response deadline provided by Stripe when available.
- Assemble evidence from the merchant's order records, including fulfilment and delivery details when available. Flag missing evidence or deadlines for review.
- Estimate win probability using scikit-learn logistic regression with calibrated probabilities. Show when there is insufficient data to produce an estimate.
- Draft a response from the available evidence. Use an LLM through a drafting provider interface with a deterministic, evidence-based template fallback. Drafting works without a paid API key.
- Let a merchant reviewer edit and explicitly approve a specific draft revision. Submit only that approved revision to Stripe test mode. Editing after approval requires fresh approval. Shopify integration is out of scope for v0.1.

## Architecture

```text
Stripe test mode -> FastAPI webhook -> PostgreSQL disputes and processed events
Seeded synthetic orders ------------> Evidence assembler
Stored dispute and evidence --------> scikit-learn scoring -> Score history
Stored dispute and evidence --------> Drafting provider (LLM or local template)
Draft, evidence and deadline -------> Merchant review -> Explicit approval
Approved draft revision ------------> Submission service -> Stripe test mode
Stripe dispute updates -------------> Webhook -> Status and outcome tracking
Scheduled deadline job -------------> List of disputes due within 72 hours
```

FastAPI serves the webhook and merchant review flows. SQLAlchemy 2 manages persistence and Alembic manages schema changes. Commit the event ID and the associated dispute changes in one transaction. Persist submission attempts and reuse the same Stripe idempotency key when retrying a submission for the same approved revision.

## Database tables

| Table | Key columns |
| --- | --- |
| `merchants` | `id`, `stripe_account_id` |
| `reviewers` | `id`, `merchant_id`, `display_name`, `created_at` |
| `api_keys` | `id`, `merchant_id`, `reviewer_id`, `key_prefix`, `key_hash`, `created_at`, `revoked_at` |
| `processed_events` | `merchant_id`, `stripe_event_id`, `processed_at` |
| `orders` | `id`, `merchant_id`, `stripe_payment_id`, `amount_minor`, `currency`, `fulfilled_at`, `delivered_at`, `product_description`, `tracking_number`, `shipping_carrier` |
| `disputes` | `id`, `merchant_id`, `stripe_dispute_id`, `order_id`, `amount_minor`, `currency`, `reason`, `status`, `outcome`, `response_due_at` |
| `dispute_scores` | `id`, `merchant_id`, `dispute_id`, `model_version`, `win_probability`, `features_hash`, `scored_at` |
| `evidence_items` | `id`, `merchant_id`, `dispute_id`, `kind`, `source_ref`, `content` |
| `response_drafts` | `id`, `merchant_id`, `dispute_id`, `revision`, `body`, `evidence_item_ids`, `grounding_passed`, `grounding_failures`, `fallback_reason`, `approved_by`, `approved_at` |
| `submissions` | `id`, `merchant_id`, `draft_id`, `idempotency_key`, `status`, `created_at`, `submitted_at`, `payload_hash`, `error_code` |
| `audit_log` | `id`, `merchant_id`, `reviewer_id`, `draft_id`, `action`, `created_at` |

Append one `dispute_scores` row per prediction to keep the full scoring history for audit.

### Constraints and indexes

- `api_keys` — `UNIQUE(key_prefix)` for authentication lookup. The reviewer foreign key includes the merchant ID.
- `processed_events` — `UNIQUE(stripe_event_id)`.
- `disputes` — `UNIQUE(merchant_id, stripe_dispute_id)` and indexes on `(merchant_id, response_due_at)` and `(merchant_id, status)`.
- `response_drafts` — `UNIQUE(dispute_id, revision)`. A revision that failed grounding cannot carry approval fields.
- `submissions` — `UNIQUE(idempotency_key)`.
- `orders` — `UNIQUE(merchant_id, stripe_payment_id)`.
- `evidence_items` — `UNIQUE(dispute_id, kind)`.
- Add foreign keys on every `*_id` column that references a local row. References between merchant-owned tables use composite foreign keys to unique `(merchant_id, id)` pairs to prevent cross-merchant links. The `stripe_*_id` columns hold external Stripe identifiers and have no local foreign-key targets.

Concurrent webhook deliveries can both pass an application-level duplicate check. Claim the event ID through the database's unique constraint in the same transaction as the dispute update so only one delivery can commit side effects. The deadline B-tree supports a per-merchant range lookup in `O(log N + K)` index work for `N` indexed disputes and `K` matches, versus `O(N)` rows examined by a full scan.

## Security and privacy

Verify signatures against the raw webhook body before trusting event data. Reject live keys and live-mode events. Resolve the merchant from the verified Stripe account mapping and enforce merchant scope in queries and record relationships. Require authenticated reviewers with access to the merchant.

Load secrets from environment variables. Store only evidence fields needed for review and submission. Omit full card numbers, CVC, full customer addresses, and raw webhook bodies from storage. Mask email addresses and keep other PII out of logs. Send only the minimum necessary evidence to a configured external drafting provider. Keep an audit record of approvals and submissions.

## Success measures

- **Model.** Use pre-response features and evaluate against synthetic outcomes on a time-based holdout kept separate from training and calibration. Track Brier score and reliability plots for calibration, ROC-AUC for ranking, and scoring coverage. Compare calibration against the win rate in the synthetic training set.
- **Business.** Track on-time submission rate, median merchant handling time per dispute, win rate among resolved submitted disputes, and recovered amount by currency. Compare against the merchant's prior process where data is available. Use test mode to verify workflow metrics and reporting. Measuring real recovery requires a later authorised live pilot.

## v0.1 decisions

- One Stripe test account maps to one demo merchant. The schema stays multi-tenant. Stripe Connect is deferred to a later version.
- Order data comes from a seeded synthetic `orders` table.
- Train and evaluate the model on a documented synthetic dataset of dispute outcomes. The README must clearly say that model metrics come from synthetic data.
- A scheduled job lists disputes due within the next 72 hours. Notifications are deferred to a later version.

## Risks

- Synthetic outcomes may differ from real merchant outcomes, so real-world calibration remains unmeasured.
- Out-of-order Stripe events can move a dispute to an outdated state. Validate state transitions before applying updates.
- Drafts can overstate the evidence. Reviewers must check claims against their sources before approval.
