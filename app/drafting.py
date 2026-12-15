import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.evidence import CHECKLISTS
from app.models import Dispute, EvidenceItem, ResponseDraft

MONTH = r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
DATE = re.compile(
    rf"\b(?:\d{{4}}-\d{{2}}-\d{{2}}|\d{{1,2}}[./-]\d{{1,2}}[./-]\d{{2,4}}|"
    rf"{MONTH}\s+\d{{1,2}}(?:st|nd|rd|th)?(?:[,]?\s+\d{{4}})?|"
    rf"\d{{1,2}}(?:st|nd|rd|th)?\s+{MONTH}(?:\s+\d{{4}})?)\b",
    re.IGNORECASE,
)
NUMBER = r"\d+(?:[,.]\d+)*"
CURRENCY = r"(?:GBP|USD|EUR|CAD|AUD|JPY|NZD|CHF|INR|CNY)"
AMOUNT = re.compile(
    rf"(?:[£$€¥₹]\s*{NUMBER}|\b{CURRENCY}\s+{NUMBER}|"
    rf"\b{NUMBER}\s*(?:{CURRENCY}|pence|cents|pounds|dollars|euros)\b)",
    re.IGNORECASE,
)
TRACKING = re.compile(
    r"\btracking(?:\s+(?:number|code|id)(?:\s+(?:is|was))?(?:[ \t]*[:=#][ \t]*|[ \t]+)|[ \t]*[:=#][ \t]*)"
    r"([A-Z0-9][A-Z0-9-]{2,79})\b",
    re.IGNORECASE,
)
STANDARD_TRACKING = re.compile(r"\b(?:1Z[A-Z0-9]{16}|[A-Z]{2}\d{9}[A-Z]{2})\b", re.IGNORECASE)
CARRIER = re.compile(
    r"\b(?:carrier\s*(?:[:=]|(?:is|was)\b)|(?:shipped|sent|delivered)\s+(?:via|with|by|using)\s+)"
    r"\s*([A-Z][^\r\n,;.!?]*?)(?=\s+(?:with\s+(?:a\s+)?tracking|on|and|under)\b|[\r\n,;.!?]|$)",
    re.IGNORECASE,
)
KNOWN_CARRIER = re.compile(r"\b(?:DHL|UPS|FedEx|Royal Mail|USPS|DPD|Evri|Canada Post|Australia Post)\b", re.IGNORECASE)
TRACKING_VALUE = re.compile(r"[A-Z0-9][A-Z0-9-]{2,79}", re.IGNORECASE)
CARRIER_VALUE = re.compile(r"[A-Za-z][A-Za-z0-9 &.'-]{1,79}")
PERSONAL_DATA = re.compile(
    r"@|\b(?:shipping|billing|customer|delivery|postal|mailing)\s+address\b|\baddress\s*:|"
    r"\bP\.?\s*O\.?\s+Box\s+\d+|"
    r"\b\d{1,6}[A-Z]?\s+(?:[\w.'-]+\s+){1,5}"
    r"(?:street|st|road|rd|avenue|ave|lane|ln|drive|dr|boulevard|blvd|court|ct|way|place|pl|crescent|close|terrace)\b|"
    r"\b[A-Z]{1,2}\d[A-Z\d]?\s*\d[A-Z]{2}\b",
    re.IGNORECASE,
)
PRIVACY_FAILURE = "Draft contains an email or address pattern."

REASON_INTROS = {
    "fraudulent": "Please review the available evidence for the disputed payment.",
    "product_not_received": "Please review the available shipping and delivery evidence for the non-receipt claim.",
    "product_unacceptable": "Please review the available product evidence for the product quality claim.",
    "duplicate": "Please review the available evidence for the duplicate charge claim.",
    "general": "Please review the available order evidence for this dispute.",
}
FIELD_LABELS = {
    "product_description": "product description",
    "shipping_date": "shipping date",
    "shipping_carrier": "carrier details",
    "shipping_tracking_number": "tracking details",
    "uncategorized_text": "delivery confirmation",
    "duplicate_charge_id": "duplicate charge reference",
    "duplicate_charge_explanation": "duplicate charge explanation",
}


@dataclass(frozen=True)
class DraftRequest:
    reason: str
    amount_minor: int
    currency: str
    deadline: datetime | None
    evidence_items: Sequence[EvidenceItem]


@dataclass(frozen=True)
class Draft:
    text: str
    evidence_item_ids: list[int]
    fallback_reason: str | None = None


class DraftingProvider(Protocol):
    def draft(self, request: DraftRequest) -> Draft: ...


def render_evidence(item: EvidenceItem) -> str | None:
    content = item.content.strip()
    if not content or PERSONAL_DATA.search(content) or "\n" in content or "\r" in content:
        return None
    match item.kind:
        case "product_description":
            return "The order record includes a product description."
        case "shipping_date" if DATE.fullmatch(content):
            return f"Shipping date: {content}"
        case "shipping_carrier" if CARRIER_VALUE.fullmatch(content):
            return f"Shipping carrier: {content}"
        case "shipping_tracking_number" if TRACKING_VALUE.fullmatch(content):
            return f"Tracking number: {content}"
        case "uncategorized_text":
            delivery = re.fullmatch(r"Delivered on (\d{4}-\d{2}-\d{2}) \(UTC\)\.", content)
            return f"Delivery date: {delivery[1]} (UTC)" if delivery else None
        case "duplicate_charge_id" if re.fullmatch(r"ch_[A-Za-z0-9]+", content):
            return f"Duplicate charge reference: {content}"
        case "duplicate_charge_explanation":
            return "The order evidence includes an explanation of the duplicate charge claim."
    return None


class TemplateDraftingProvider:
    def draft(self, request: DraftRequest) -> Draft:
        reason = request.reason if request.reason in REASON_INTROS else "general"
        evidence = {item.kind: item for item in request.evidence_items}
        lines = ["Dear Disputes Team,", REASON_INTROS[reason], "Evidence available for review:"]
        references = []
        missing = []
        for field in CHECKLISTS[reason]:
            item = evidence.get(field)
            line = render_evidence(item) if item is not None else None
            if line is None:
                missing.append(FIELD_LABELS[field])
            else:
                references.append(item.id)
                lines.append(f"- {line}")
        if not references:
            lines.append("- No order evidence is available.")
        if missing:
            lines.append("Missing evidence: " + ", ".join(missing) + ".")
        lines.extend(("Thank you for reviewing this dispute.", "Merchant dispute team"))
        return Draft("\n".join(lines), references)


def detect_facts(text: str) -> list[tuple[str, str]]:
    return [
        *(("date", match.group()) for match in DATE.finditer(text)),
        *(("amount", match.group()) for match in AMOUNT.finditer(text)),
        *(("tracking number", match.group(1)) for match in TRACKING.finditer(text)),
        *(("tracking number", match.group()) for match in STANDARD_TRACKING.finditer(text)),
        *(("carrier", match.group(1).strip()) for match in CARRIER.finditer(text)),
        *(("carrier", match.group()) for match in KNOWN_CARRIER.finditer(text)),
    ]


def canonical_fact(kind: str, value: str) -> tuple[str, str]:
    return kind, " ".join(value.split()).casefold()


def check_grounding(draft_text: str, evidence_items: Sequence[EvidenceItem]) -> list[str]:
    if PERSONAL_DATA.search(draft_text):
        return [PRIVACY_FAILURE]

    supported = set()
    for item in evidence_items:
        if PERSONAL_DATA.search(item.content):
            continue
        # Only structured facts can ground claims. Free-text descriptions could contain instructions.
        rendered = render_evidence(item)
        if rendered:
            supported.update(canonical_fact(kind, value) for kind, value in detect_facts(rendered))
        if item.kind == "order_amount" and AMOUNT.fullmatch(item.content.strip()):
            supported.add(canonical_fact("amount", item.content))
        if item.kind == "shipping_carrier" and rendered:
            supported.add(canonical_fact("carrier", item.content))
        if item.kind == "shipping_tracking_number" and rendered:
            supported.add(canonical_fact("tracking number", item.content))

    return list(dict.fromkeys(
        f"{kind}: {value}" for kind, value in detect_facts(draft_text) if canonical_fact(kind, value) not in supported
    ))


def cited_evidence(draft: Draft, evidence_items: Sequence[EvidenceItem]) -> list[EvidenceItem]:
    available = {item.id: item for item in evidence_items}
    return [available[item_id] for item_id in dict.fromkeys(draft.evidence_item_ids) if item_id in available]


def grounding_failures(draft: Draft, evidence_items: Sequence[EvidenceItem]) -> list[str]:
    cited = cited_evidence(draft, evidence_items)
    failures = check_grounding(draft.text, cited)
    if set(draft.evidence_item_ids) - {item.id for item in cited}:
        failures.append("Draft cited an unavailable evidence item.")
    return failures


def draft_dispute(
    session: Session, *, merchant_id: int, dispute_id: int, provider: DraftingProvider,
) -> ResponseDraft:
    dispute = session.scalar(
        select(Dispute).where(Dispute.merchant_id == merchant_id, Dispute.id == dispute_id).with_for_update()
    )
    if dispute is None:
        raise LookupError("Dispute not found for merchant")

    evidence = session.scalars(
        select(EvidenceItem)
        .where(EvidenceItem.merchant_id == merchant_id, EvidenceItem.dispute_id == dispute_id)
        .order_by(EvidenceItem.id)
    ).all()
    allowed = [item for item in evidence if item.kind in FIELD_LABELS and not PERSONAL_DATA.search(item.content)]
    draft = provider.draft(DraftRequest(
        dispute.reason, dispute.amount_minor, dispute.currency, dispute.response_due_at, allowed,
    ))
    cited = cited_evidence(draft, allowed)
    failures = grounding_failures(draft, allowed)
    revision = session.scalar(select(func.max(ResponseDraft.revision)).where(
        ResponseDraft.merchant_id == merchant_id, ResponseDraft.dispute_id == dispute_id,
    ))
    record = ResponseDraft(
        merchant_id=merchant_id,
        dispute_id=dispute_id,
        revision=(revision or 0) + 1,
        body="Draft withheld because it contains personal data." if PRIVACY_FAILURE in failures else draft.text,
        evidence_item_ids=[item.id for item in cited],
        grounding_passed=not failures,
        grounding_failures=failures,
        fallback_reason=draft.fallback_reason,
    )
    session.add(record)
    session.flush()
    return record
