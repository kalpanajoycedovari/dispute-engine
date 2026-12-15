import base64
import hmac
import re
import secrets
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated
from urllib.parse import parse_qs

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi import Path as RoutePath
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.templating import Jinja2Templates

from app.config import http_origin
from app.demo_data import DEMO_PREFIX, simulate_submission
from app.disputes_api import dispute_views
from app.drafting import FIELD_LABELS, listed_missing_evidence
from app.models import Dispute
from app.submission import approve_draft

UI_ROOT = Path(__file__).parent
router = APIRouter(include_in_schema=False)
templates = Jinja2Templates(directory=UI_ROOT / "templates")
CaseID = Annotated[int, RoutePath(gt=0, lt=2**63)]
TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
EXPIRED_FORM = "This page expired, please reload"
ERROR_COPY = {
    403: ("Form not accepted", "The request could not be verified. Open the case again and retry."),
    404: ("Page not found", "This demo page or dispute is unavailable."),
    409: ("Action unavailable", "The dispute or draft is no longer in the right state for this action. Check its current status."),
    429: ("Too many requests", "Wait a minute before trying another demo action."),
    500: ("Something went wrong", "The demo could not complete your request. Return to the queue and try again."),
}


def is_demo_page(path: str) -> bool:
    return path in {"/", "/demo"} or path.startswith("/demo/")


def demo_error(request: Request, status: int, *, expired: bool = False, headers=None):
    title, message = ERROR_COPY.get(status, ("Request unavailable", "Return to the queue and try again."))
    if expired:
        title, message = EXPIRED_FORM, "Reload the dispute before approving or submitting it."
    return templates.TemplateResponse(request, "demo_error.html", {
        "title": title, "message": message,
        "reload_case_id": request.path_params.get("case_id") if expired else None,
        "demo_enabled": getattr(request.app.state, "demo_identity", None) is not None,
    }, status_code=status, headers=headers)


def demo_identity(request: Request) -> tuple[int, int]:
    identity = getattr(request.app.state, "demo_identity", None)
    if identity is None:
        raise HTTPException(404, "Demo mode is disabled")
    return identity


def demo_session(request: Request, identity: Annotated[tuple[int, int], Depends(demo_identity)]):
    with Session(request.app.state.demo_engine) as session:
        yield session


DemoSession = Annotated[Session, Depends(demo_session)]


def cookie_name(request: Request) -> str:
    return "__Host-demo_csrf" if request.url.scheme == "https" else "demo_csrf"


def csrf_signature(request: Request, nonce: bytes) -> bytes:
    return hmac.digest(request.app.state.demo_csrf_key, nonce, "sha256")[:16]


def csrf_is_current(request: Request, token: str) -> bool:
    if not TOKEN.fullmatch(token):
        return False
    raw = base64.urlsafe_b64decode(token + "=")
    return hmac.compare_digest(raw[16:], csrf_signature(request, raw[:16]))


async def check_form(request: Request, identity: Annotated[tuple[int, int], Depends(demo_identity)]) -> None:
    address = request.client.host if request.client else "unknown"
    retry_after = request.app.state.demo_post_limiter.retry_after(address)
    if retry_after is not None:
        raise HTTPException(429, "Too many demo requests", headers={"Retry-After": str(retry_after)})
    cookie = request.cookies.get(cookie_name(request), "")
    if request.headers.get("content-type", "").split(";")[0] != "application/x-www-form-urlencoded":
        raise HTTPException(403, "Invalid CSRF token")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 256:
            raise HTTPException(413, "Demo form is too large")
        body.extend(chunk)
    try:
        tokens = parse_qs(body.decode("ascii"), max_num_fields=2).get("csrf_token", [])
    except (UnicodeError, ValueError):
        raise HTTPException(403, "Invalid CSRF token") from None
    if len(tokens) != 1 or not TOKEN.fullmatch(tokens[0]):
        raise HTTPException(403, "Invalid CSRF token")
    if not csrf_is_current(request, tokens[0]):
        raise HTTPException(403, EXPIRED_FORM)
    if not TOKEN.fullmatch(cookie) or not secrets.compare_digest(cookie, tokens[0]):
        raise HTTPException(403, "Invalid CSRF token")
    origin = request.headers.get("origin")
    source = http_origin(origin) if origin is not None else http_origin(request.headers.get("referer", ""), referer=True)
    if source not in request.app.state.demo_allowed_origins:
        raise HTTPException(403, "Invalid form origin")


def synthetic_disputes(merchant_id: int):
    return select(Dispute).where(
        Dispute.merchant_id == merchant_id, Dispute.stripe_dispute_id.startswith(DEMO_PREFIX, autoescape=True),
    )


def show_dispute(session: Session, merchant_id: int, case_id: int) -> Dispute:
    dispute = session.scalar(synthetic_disputes(merchant_id).where(Dispute.id == case_id))
    if dispute is None:
        raise HTTPException(404, "Dispute not found")
    return dispute


def display_values(item: dict) -> dict:
    major, minor = divmod(item["amount_minor"], 100)
    prefix = "£" if item["currency"] == "GBP" else f'{item["currency"]} '
    item["amount"] = f"{prefix}{major:,}.{minor:02d}"
    item["reason_label"] = item["reason"].replace("_", " ").capitalize()
    item["score_label"] = (
        f'{item["win_probability"]}%' if isinstance(item["win_probability"], int) else "Insufficient data"
    )
    return item


@router.get("/", response_class=HTMLResponse)
def landing(request: Request):
    return templates.TemplateResponse(request, "landing.html", {
        "demo_enabled": getattr(request.app.state, "demo_identity", None) is not None,
    })


@router.get("/demo", response_class=HTMLResponse)
def demo_queue(request: Request, session: DemoSession):
    merchant_id, _ = demo_identity(request)
    rows = list(session.scalars(synthetic_disputes(merchant_id).order_by(
        Dispute.response_due_at.asc().nulls_last(), Dispute.id,
    )))
    items = [display_values(item) for item in dispute_views(session, merchant_id, rows, demo=True)]
    resolved = [item for item in items if item["status"] in {"won", "lost"}]
    open_cases = [item for item in items if item["status"] not in {"won", "lost"}]
    return templates.TemplateResponse(request, "queue.html", {
        "open_cases": open_cases, "resolved": resolved, "demo_enabled": True,
    })


@router.get("/demo/disputes/{case_id}", response_class=HTMLResponse)
def demo_detail(request: Request, session: DemoSession, case_id: CaseID):
    merchant_id, _ = demo_identity(request)
    dispute = show_dispute(session, merchant_id, case_id)
    item = display_values(dispute_views(session, merchant_id, [dispute], detail=True, demo=True)[0])
    draft = item["latest_draft"]
    cookie = request.cookies.get(cookie_name(request), "")
    token = cookie
    if not csrf_is_current(request, cookie):
        nonce = secrets.token_bytes(16)
        token = base64.urlsafe_b64encode(nonce + csrf_signature(request, nonce)).decode("ascii").rstrip("=")
    response = templates.TemplateResponse(request, "detail.html", {
        "item": item, "draft": draft, "demo_enabled": True, "csrf_token": token, "field_labels": FIELD_LABELS,
        "grounded": draft is not None and all(
            failure.startswith("incomplete:") for failure in draft["grounding_failures"]
        ),
        "complete": draft is not None and set(item["missing_evidence"]) <= listed_missing_evidence(draft["text"]),
        "actionable": dispute.status == "needs_response" and dispute.response_due_at is not None
        and dispute.response_due_at > datetime.now(UTC),
    })
    if cookie != token:
        response.set_cookie(cookie_name(request), token, httponly=True, samesite="strict",
                            secure=request.url.scheme == "https")
    return response


@router.post("/demo/disputes/{case_id}/approve/{revision}", dependencies=[Depends(check_form)])
def demo_approve(request: Request, session: DemoSession, case_id: CaseID,
                 revision: Annotated[int, RoutePath(gt=0, lt=2**31)]):
    merchant_id, reviewer_id = demo_identity(request)
    dispute = show_dispute(session, merchant_id, case_id)
    if dispute.status != "needs_response" or dispute.response_due_at is None or dispute.response_due_at <= datetime.now(UTC):
        raise HTTPException(409, "Dispute has no active response deadline")
    approve_draft(session, merchant_id, reviewer_id, case_id, revision)
    session.commit()
    return RedirectResponse(f"/demo/disputes/{case_id}", status_code=303)


@router.post("/demo/disputes/{case_id}/submit", dependencies=[Depends(check_form)])
def demo_submit(request: Request, session: DemoSession, case_id: CaseID):
    merchant_id, reviewer_id = demo_identity(request)
    simulate_submission(session, merchant_id, reviewer_id, case_id)
    session.commit()
    return RedirectResponse(f"/demo/disputes/{case_id}", status_code=303)
