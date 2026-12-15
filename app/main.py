import logging
import secrets
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Annotated

import anyio
from fastapi import Depends, FastAPI, Header, HTTPException, Path, Query, Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import create_engine, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.config import Settings
from app.demo_data import resolve_demo_submissions, seed_demo
from app.demo_ui import EXPIRED_FORM, UI_ROOT, demo_error, is_demo_page, router as demo_router
from app.disputes_api import dispute_views, list_disputes
from app.drafting import Draft, DraftRequest, draft_dispute, render_evidence
from app.models import ApiKey, Dispute
from app.reviewer_auth import ReviewerRateLimiter, authenticate_key
from app.stripe_webhook import process_stripe_webhook
from app.submission import approve_draft, submit_dispute

settings = Settings()
engine = create_engine(settings.database_url, pool_pre_ping=True, connect_args={"connect_timeout": 5}, hide_parameters=True)
logger = logging.getLogger(__name__)


def initialize_demo() -> tuple[int, int]:
    with Session(engine) as session, session.begin():
        return seed_demo(session)


def resolve_demo(merchant_id: int) -> None:
    with Session(engine) as session, session.begin():
        resolve_demo_submissions(session, merchant_id, datetime.now(UTC))


async def demo_resolution_loop(merchant_id: int) -> None:
    while True:
        try:
            await run_in_threadpool(resolve_demo, merchant_id)
        except SQLAlchemyError:
            logger.warning("Demo resolution temporarily unavailable")
        await anyio.sleep(1)


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.demo_identity = None
    if not settings.demo_mode:
        yield
        return
    settings.reject_demo_stripe_credentials()
    app.state.demo_engine = engine
    app.state.demo_post_limiter = ReviewerRateLimiter()
    app.state.demo_csrf_key = secrets.token_bytes(32)
    app.state.demo_allowed_origins = settings.demo_allowed_origins
    app.state.demo_identity = await run_in_threadpool(initialize_demo)
    try:
        async with anyio.create_task_group() as tasks:
            tasks.start_soon(demo_resolution_loop, app.state.demo_identity[0])
            try:
                yield
            finally:
                tasks.cancel_scope.cancel()
    finally:
        app.state.demo_identity = None


app = FastAPI(title="Dispute Engine", lifespan=lifespan)
app.mount("/assets", StaticFiles(directory=UI_ROOT / "static"), name="assets")
app.include_router(demo_router)
reviewer_bearer = HTTPBearer(auto_error=False)
reviewer_rate_limiter = ReviewerRateLimiter()


@app.exception_handler(StarletteHTTPException)
async def route_http_error(request: Request, error: StarletteHTTPException):
    if is_demo_page(request.url.path) and error.status_code >= 400:
        return demo_error(request, error.status_code, expired=error.detail == EXPIRED_FORM, headers=error.headers)
    return await http_exception_handler(request, error)


@app.middleware("http")
async def demo_security_headers(request: Request, call_next):
    path = request.url.path
    demo_page = is_demo_page(path)
    try:
        response = await call_next(request)
    except Exception:
        if not demo_page:
            raise
        logger.error("Demo page request failed")
        response = demo_error(request, 500)
    if demo_page or path.startswith("/assets/"):
        response.headers["Content-Security-Policy"] = (
            "default-src 'none'; style-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
        )
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["Cache-Control"] = "no-store"
    return response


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
    if settings.demo_mode:
        raise HTTPException(404, "Not found")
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


def authenticated_reviewer(
    session: Annotated[Session, Depends(reviewer_session)],
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(reviewer_bearer)],
) -> ApiKey:
    record = None
    if credentials is not None:
        record = authenticate_key(session, credentials.credentials, settings.reviewer_api_key_pepper.get_secret_value())
    if record is None:
        raise HTTPException(status_code=401, detail="Invalid reviewer API key", headers={"WWW-Authenticate": "Bearer"})
    retry_after = reviewer_rate_limiter.retry_after(record.id)
    if retry_after is not None:
        raise HTTPException(status_code=429, detail="Rate limit exceeded", headers={"Retry-After": str(retry_after)})
    return record


def reviewer_merchant_id(reviewer: Annotated[ApiKey, Depends(authenticated_reviewer)]) -> int:
    return reviewer.merchant_id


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


class EditedDraft(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    text: str = Field(min_length=1, max_length=20_000)

    def draft(self, request: DraftRequest) -> Draft:
        return Draft(self.text, [item.id for item in request.evidence_items if render_evidence(item) is not None])


@app.post("/disputes/{id}/drafts", status_code=201)
def edit_dispute_draft(
    id: Annotated[int, Path(gt=0, lt=2**63)], edited: EditedDraft,
    session: Annotated[Session, Depends(reviewer_session)],
    reviewer: Annotated[ApiKey, Depends(authenticated_reviewer)],
) -> dict:
    try:
        draft = draft_dispute(session, merchant_id=reviewer.merchant_id, dispute_id=id, provider=edited)
    except LookupError:
        raise HTTPException(404, "Dispute not found") from None
    result = {"revision": draft.revision, "grounding_passed": draft.grounding_passed,
              "grounding_failures": draft.grounding_failures, "approved_at": draft.approved_at}
    session.commit()
    return result


@app.post("/disputes/{id}/drafts/{revision}/approve")
def approve_dispute_draft(
    id: Annotated[int, Path(gt=0, lt=2**63)], revision: Annotated[int, Path(gt=0, lt=2**31)],
    session: Annotated[Session, Depends(reviewer_session)],
    reviewer: Annotated[ApiKey, Depends(authenticated_reviewer)],
) -> dict:
    draft = approve_draft(session, reviewer.merchant_id, reviewer.reviewer_id, id, revision)
    result = {"revision": draft.revision, "approved_by": int(draft.approved_by), "approved_at": draft.approved_at}
    session.commit()
    return result


@app.post("/disputes/{id}/submit")
def submit_approved_dispute(
    id: Annotated[int, Path(gt=0, lt=2**63)],
    session: Annotated[Session, Depends(reviewer_session)],
    reviewer: Annotated[ApiKey, Depends(authenticated_reviewer)],
) -> dict:
    if settings.demo_mode:
        raise HTTPException(404, "Not found")
    return submit_dispute(session, reviewer, id, settings.stripe_secret_key.get_secret_value())
