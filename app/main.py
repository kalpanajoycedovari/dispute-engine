from typing import Annotated

from fastapi import Depends, FastAPI, Header, HTTPException, Path, Query, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import create_engine, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.config import Settings
from app.disputes_api import dispute_views, list_disputes
from app.models import Dispute
from app.reviewer_auth import ReviewerRateLimiter, authenticate_key
from app.stripe_webhook import process_stripe_webhook

settings = Settings()
engine = create_engine(settings.database_url, pool_pre_ping=True, connect_args={"connect_timeout": 5}, hide_parameters=True)
app = FastAPI(title="Dispute Engine")
reviewer_bearer = HTTPBearer(auto_error=False)
reviewer_rate_limiter = ReviewerRateLimiter()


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


def reviewer_session():
    with Session(engine) as session:
        yield session


def reviewer_merchant_id(
    session: Annotated[Session, Depends(reviewer_session)],
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(reviewer_bearer)],
) -> int:
    record = None
    if credentials is not None:
        record = authenticate_key(session, credentials.credentials, settings.reviewer_api_key_pepper.get_secret_value())
    if record is None:
        raise HTTPException(status_code=401, detail="Invalid reviewer API key", headers={"WWW-Authenticate": "Bearer"})
    retry_after = reviewer_rate_limiter.retry_after(record.id)
    if retry_after is not None:
        raise HTTPException(status_code=429, detail="Rate limit exceeded", headers={"Retry-After": str(retry_after)})
    return record.merchant_id


@app.get("/disputes")
def get_disputes(
    session: Annotated[Session, Depends(reviewer_session)],
    merchant_id: Annotated[int, Depends(reviewer_merchant_id)],
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    cursor: Annotated[str | None, Query(max_length=180)] = None,
) -> dict:
    return list_disputes(session, merchant_id, limit, cursor)


@app.get("/disputes/{id}")
def get_dispute(
    id: Annotated[int, Path(gt=0, lt=2**63)],
    session: Annotated[Session, Depends(reviewer_session)],
    merchant_id: Annotated[int, Depends(reviewer_merchant_id)],
) -> dict:
    dispute = session.scalar(select(Dispute).where(Dispute.merchant_id == merchant_id, Dispute.id == id))
    if dispute is None:
        raise HTTPException(status_code=404, detail="Dispute not found")
    return dispute_views(session, merchant_id, [dispute], detail=True)[0]
