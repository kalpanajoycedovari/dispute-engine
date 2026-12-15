import hmac
import math
import re
import secrets
from collections import deque
from threading import Lock
from time import monotonic

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.models import ApiKey, Reviewer

KEY_PATTERN = re.compile(r"([0-9a-f]{12})\.[A-Za-z0-9_-]{43}")


def valid_pepper(pepper: str) -> bool:
    return len(pepper.encode("utf-8")) >= 32


def key_digest(key: str, pepper: str) -> str:
    return hmac.digest(pepper.encode("utf-8"), key.encode("ascii"), "sha256").hex()


def issue_key(session: Session, merchant_id: int, display_name: str, pepper: str) -> str:
    if not valid_pepper(pepper):
        raise ValueError("Configure REVIEWER_API_KEY_PEPPER before issuing keys.")
    reviewer = Reviewer(merchant_id=merchant_id, display_name=display_name)
    session.add(reviewer)
    session.flush()

    while True:
        prefix = secrets.token_hex(6)
        key = f"{prefix}.{secrets.token_urlsafe(32)}"
        record = insert(ApiKey).values(
            merchant_id=merchant_id, reviewer_id=reviewer.id, key_prefix=prefix, key_hash=key_digest(key, pepper),
        )
        inserted = session.scalar(record.on_conflict_do_nothing(constraint="uq_api_keys_key_prefix").returning(ApiKey.id))
        if inserted is not None:
            return key


def authenticate_key(session: Session, key: str, pepper: str) -> ApiKey | None:
    match = KEY_PATTERN.fullmatch(key)
    if match is None or not valid_pepper(pepper):
        return None
    # The global key prefix identifies the merchant before tenant-scoped data can be read.
    record = session.scalar(select(ApiKey).where(ApiKey.key_prefix == match[1]))
    expected = record.key_hash if record is not None else "0" * 64
    matches = hmac.compare_digest(key_digest(key, pepper), expected)
    return record if matches and record is not None and record.revoked_at is None else None


class ReviewerRateLimiter:
    def __init__(self) -> None:
        self.requests: dict[int | str, deque[float]] = {}
        self.lock = Lock()

    def retry_after(self, key_id: int | str) -> int | None:
        with self.lock:
            now = monotonic()
            recent = self.requests.setdefault(key_id, deque())
            while recent and recent[0] <= now - 60:
                recent.popleft()
            if len(recent) >= 60:
                return math.ceil(recent[0] + 60 - now)
            recent.append(now)
            return None
