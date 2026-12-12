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
