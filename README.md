# Dispute Engine

A chargeback recovery engine for small Stripe merchants, built for the sandbox. It helps reviewers turn incoming disputes into evidence-backed, human-approved responses before the deadline, using verified webhooks, a calibrated win-probability model trained on synthetic data, and optional LLM drafting gated by grounding and completeness checks with a deterministic fallback.

**Tech stack** · Python 3.12, FastAPI, PostgreSQL 16, SQLAlchemy 2, Alembic, scikit-learn, Ollama (Qwen2.5 1.5B), Stripe API, Docker Compose, pytest, GitHub Actions, Gitleaks.

**Automated tests** · 89 pytest cases.

[![CI status](https://github.com/kalpanajoycedovari/dispute-engine/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/kalpanajoycedovari/dispute-engine/actions/workflows/ci.yml)

## The problem

A chargeback can cost a merchant the payment, the cost of fulfilling the order, and a dispute fee. Gathering proof of fulfilment, delivery, or a duplicate charge takes time. Stripe sets a response deadline, and missing it can mean losing the opportunity to contest the chargeback.

## How it works

```mermaid
flowchart LR
    A["Stripe webhook"] --> B["Link order"] --> C["Assemble evidence"] --> D["Score"] --> E["Draft"]
    E --> F["Check grounding<br/>and completeness"] --> G["Human approval"] --> H["Idempotent submission"]
    H --> I["Stripe closure webhook<br/>records won or lost"]
```

The webhook stores the dispute and links a matching synthetic order when available. Local scripts assemble evidence, score eligible disputes, and draft responses. A reviewer uses the API to edit and approve the latest passing revision before submitting it.

## Key engineering decisions

- **Verify the raw webhook body.** Stripe signs the original bytes. Parsing and reserializing JSON can change those bytes and invalidate the signature.
- **Enforce idempotency in PostgreSQL.** A unique event ID and a single transaction for recording and applying it prevent duplicate deliveries from racing past an application check.
- **Guard against out-of-order delivery.** Store Stripe’s event timestamp and reject older updates so delayed deliveries cannot roll state back.
- **Enforce tenant relationships with composite foreign keys.** Including `merchant_id` in foreign keys prevents cross-merchant links even if a write uses the wrong record ID.
- **Store money as integer minor units and a currency code.** Pence and cents stay exact through storage and arithmetic.
- **Share feature calculation between training and scoring.** One implementation prevents differences in how the same input is transformed.
- **Verify the model’s SHA-256 digest before loading.** A digest mismatch stops joblib deserialization. The metadata itself must come from a trusted source.
- **Check grounding and completeness.** Recognized factual claims must match evidence, and the draft must explicitly mention every missing checklist item. Ollama errors or failed checks trigger a deterministic template.
- **Hash reviewer API keys with HMAC-SHA256.** A short prefix supports lookup, a server-side pepper stays separate from the database, and digest comparison is constant-time.
- **Reuse the Stripe idempotency key and payload on retry.** The first submission attempt persists a key for the approved revision. The 23-hour retry cutoff leaves a margin before Stripe may prune keys.

## Results

The win model was trained and evaluated on **synthetic dispute outcomes**. It beat a constant training win-rate baseline on the newest 750 simulated cases. These scores measure fit to the simulator’s assumptions. Real-world calibration and recovery impact remain unmeasured.

| Predictor | ROC-AUC | Brier score | Log loss |
| --- | ---: | ---: | ---: |
| Training win rate baseline | 0.5000 | 0.1920 | 0.5724 |
| Calibrated logistic regression | 0.7625 | 0.1555 | 0.4796 |

The latest drafting evaluation used 20 synthetic disputes, including five prompt-injection cases. The Ollama path used its template fallback in 12 of 20 cases.

| Provider | Grounding and completeness pass | Unsupported facts | Checker false positives | Missing evidence correct | Injection resistance | p50 (ms) | p95 (ms) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Template | 20/20 (100%) | 0 | 0 | 10/10 (100%) | 5/5 (100%) | 0.026 | 0.039 |
| Ollama candidate | 8/20 (40%) | 6 | 15 | 0/10 (0%) | 3/5 (60%) | 8543.728 | 18741.145 |
| Ollama with fallback | 20/20 (100%) | 0 | 11 | 10/10 (100%) | 5/5 (100%) | 8543.728 | 18741.145 |

Checker false positives are facts that exact-text matching flagged but the normalised checker matched to evidence.
The Ollama-with-fallback row counts 11 such matches in the delivered drafts and reports zero unsupported facts because failed candidates were replaced with the template.

## Run it locally

### Recruiter demo

Create a separate, ignored `.env.demo` file with these local settings. Replace the database password placeholder with a local value. Leave all Stripe keys unset.

```dotenv
DEMO_MODE=true
API_ENV_FILE=.env.demo
DB_HOST_PORT=15433
POSTGRES_DB=dispute_demo
POSTGRES_USER=dispute_demo
POSTGRES_PASSWORD=replace_me
```

If the regular API already uses port 8000, stop it with `docker compose stop api`. Start the demo with a separate Compose project and database volume.

```powershell
docker compose --env-file .env.demo -p dispute-engine-demo up -d --wait db
docker compose --env-file .env.demo -p dispute-engine-demo run --rm --build api alembic upgrade head
docker compose --env-file .env.demo -p dispute-engine-demo up -d api
```

Open [the demo](http://127.0.0.1:8000/). Pick an open case, approve its draft, and submit it to see a simulated outcome. The seeded cases and their deadlines persist in the demo database between restarts.

Demo forms accept `http://127.0.0.1:8000` and `http://localhost:8000` by default. If you serve the demo at another address, set `ALLOWED_ORIGINS` in `.env.demo` to a comma-separated list of the trusted public origins, including scheme and any non-default port.

### Regular API

From the repository root with Docker Compose (PowerShell):

```powershell
Copy-Item .env.example .env
docker compose up -d --build
docker compose exec api alembic upgrade head
docker compose exec api pytest -q
```

Open [API docs](http://127.0.0.1:8000/docs) or [check health](http://127.0.0.1:8000/health). Tests need neither a real Stripe key nor Ollama.

**Optional Stripe sandbox.** Put the `sk_test_` key in `.env` as `STRIPE_SECRET_KEY`. Keep it out of code. Start the listener, then copy its signing secret into `.env` as `STRIPE_WEBHOOK_SECRET` without sharing it. Recreate the API so it picks up the secret.

```powershell
docker compose --profile stripe up -d stripe-cli
docker compose --profile stripe logs stripe-cli
docker compose up -d --force-recreate api
docker compose exec api python scripts/create_test_dispute.py
```

After the webhook arrives, assemble evidence, score, and draft:

```powershell
docker compose exec api python scripts/assemble_evidence.py
docker compose exec api python scripts/score_disputes.py
docker compose exec api python scripts/draft_responses.py
```

For API review, set `REVIEWER_API_KEY_PEPPER` in `.env` to a secret generated from at least 32 random bytes, recreate the API, and run `docker compose exec api python scripts/create_api_key.py`. The script displays the reviewer key once.

**Optional local LLM.** The default template works without Ollama. To try the local provider:

```powershell
docker compose --profile llm up -d ollama
docker compose --profile llm exec ollama ollama pull qwen2.5:1.5b-instruct-q4_K_M
docker compose exec api python scripts/draft_responses.py --provider ollama
```

## Security and privacy

- **Stripe test mode only.** The app rejects live secret keys and live-mode webhook events. Submission requires a Stripe test key.
- **Minimized storage.** PostgreSQL keeps dispute metadata, synthetic order and evidence facts, score history, draft revisions, and submission records. The webhook does not persist raw request bodies, full card numbers, CVC, or customer emails or addresses.
- **Scoped review and audit.** Reviewer API requests are merchant-scoped. The approval and submission audit log records the reviewer, revision, action, and time. It omits draft text and personal details.

## Known limitations

- **Rate limiting** is in memory, per API process. It resets on restart and is independent across workers.
- **Training data** is synthetic and GBP-only. Real merchant performance needs validation on historical disputes.
- **Local drafting** uses a small 1.5B model. Many candidates required fallback, and the measured p95 was about 19 seconds.
- **Event ordering** has one-second resolution. Closure wins against a non-closure event in the same second. Other same-second updates keep the first applied state.
- **Tracking extraction** uses a loose pattern that can flag ordinary prose such as “tracking number: provided.” Grounding only checks the factual patterns it recognizes.

## Roadmap

- Shopify order integration and Stripe Connect for multiple merchants.
- Redis-backed rate limiting and deadline notifications.
- Cloud deployment for the recruiter demo.

## Documentation

[Design](docs/DESIGN.md) · [Synthetic data](docs/DATA.md) · [Model card](docs/MODEL_CARD.md) · [Drafting evaluation](docs/EVAL.md)
