import json
import os
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import stripe
from pydantic import ValidationError
from sqlalchemy import create_engine, insert
from sqlalchemy.exc import SQLAlchemyError

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import Settings
from app.models import Order
from app.stripe_webhook import seed_demo_merchant


def main() -> int:
    api_key = os.environ.get("STRIPE_SECRET_KEY", "")
    if not api_key.startswith("sk_test_"):
        print("STRIPE_SECRET_KEY must start with sk_test_.", file=sys.stderr)
        return 1

    try:
        engine = create_engine(Settings().database_url, hide_parameters=True)
    except (ValidationError, SQLAlchemyError):
        print("Could not configure the synthetic order database.", file=sys.stderr)
        return 1

    try:
        intent = stripe.PaymentIntent.create(
            api_key=api_key,
            amount=100,
            currency="gbp",
            payment_method="pm_card_createDispute",
            automatic_payment_methods={"enabled": True, "allow_redirects": "never"},
        )
        now = datetime.now(UTC)
        with engine.begin() as connection:
            merchant_id = seed_demo_merchant(connection)
            connection.execute(
                insert(Order).values(
                    merchant_id=merchant_id,
                    stripe_payment_id=intent.id,
                    amount_minor=intent.amount,
                    currency=intent.currency.upper(),
                    fulfilled_at=now - timedelta(days=2),
                    delivered_at=now - timedelta(days=1),
                    product_description="SYNTHETIC TEST ORDER - Demo Widget",
                    tracking_number=f"FAKE-CARRIER-{uuid4().hex[:12].upper()}",
                    shipping_carrier="SYNTHETIC TEST CARRIER",
                )
            )
        intent = stripe.PaymentIntent.confirm(intent.id, api_key=api_key)
    except stripe.StripeError as error:
        print(f"Stripe sandbox payment failed ({type(error).__name__}).", file=sys.stderr)
        return 1
    except SQLAlchemyError:
        print("Could not store the synthetic order.", file=sys.stderr)
        return 1
    finally:
        engine.dispose()

    print(json.dumps({
        "payment_intent_id": intent.id,
        "charge_id": intent.latest_charge,
        "status": intent.status,
    }))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
