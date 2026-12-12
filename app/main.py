from typing import Annotated

from fastapi import FastAPI, Header, HTTPException, Request
from sqlalchemy import create_engine, text
from sqlalchemy.exc import SQLAlchemyError
from starlette.concurrency import run_in_threadpool

from app.config import Settings
from app.stripe_webhook import process_stripe_webhook

settings = Settings()
engine = create_engine(settings.database_url, pool_pre_ping=True, connect_args={"connect_timeout": 5})
app = FastAPI(title="Dispute Engine")


@app.get("/health")
def health() -> dict[str, str]:
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1")).scalar_one()
    except SQLAlchemyError:
        raise HTTPException(status_code=503, detail="Database unavailable") from None
    return {"status": "ok"}


@app.post("/webhooks/stripe")
async def stripe_webhook(
    request: Request,
    stripe_signature: Annotated[str | None, Header()] = None,
) -> dict[str, str]:
    await run_in_threadpool(
        process_stripe_webhook,
        engine,
        await request.body(),
        stripe_signature,
        settings.stripe_webhook_secret.get_secret_value(),
    )
    return {"status": "ok"}
