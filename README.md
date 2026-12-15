# Dispute Engine

Local Stripe test-mode dispute recovery engine.

## Run locally

From the repository root, copy the example settings (PowerShell):

    Copy-Item .env.example .env

Use local-only placeholder credentials for development; never use live Stripe keys.
Start PostgreSQL and the API, then run the tests:

    docker compose up -d --build
    docker compose exec api pytest -q

PostgreSQL is exposed locally at 127.0.0.1:15432 (container port 5432).
Check http://127.0.0.1:8000/health. A healthy API and database return {"status": "ok"}.

Stop the services without removing the database volume:

    docker compose down

## Offline model training

With the API container running:

    docker compose exec api python -m ml.generate_dataset
    docker compose exec api python -m ml.train

The dataset and all reported model metrics are synthetic. See [data assumptions](docs/DATA.md) and the [model card](docs/MODEL_CARD.md).

## Reviewer API

Set `REVIEWER_API_KEY_PEPPER` in `.env` to a secret generated from at least 32 random bytes and recreate the API container. After migrating, `docker compose exec api python scripts/create_api_key.py` prints a demo reviewer key once. Save it securely and send it in the `Authorization: Bearer <key>` header. The database keeps a public lookup prefix and a keyed HMAC-SHA256 digest. With 32 bytes of random key material, key guessing is already infeasible. The pepper adds separation between the database and key verification.

`GET /disputes` takes `limit` (1–100) and an optional `cursor` from `next_cursor`. Deadlines sort earliest first and undated disputes appear last. `win_probability` is an integer percentage or `insufficient data`. `GET /disputes/{id}` adds evidence and the latest draft text. Both routes share a rolling limit of 60 requests per key per minute in the local API process.
