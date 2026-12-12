import json
import os
import sys

import stripe


def main() -> int:
    api_key = os.environ.get("STRIPE_SECRET_KEY", "")
    if not api_key.startswith("sk_test_"):
        print("STRIPE_SECRET_KEY must start with sk_test_.", file=sys.stderr)
        return 1

    try:
        intent = stripe.PaymentIntent.create(
            api_key=api_key,
            amount=100,
            currency="gbp",
            payment_method="pm_card_createDispute",
            automatic_payment_methods={"enabled": True, "allow_redirects": "never"},
            confirm=True,
        )
    except stripe.StripeError as error:
        print(f"Stripe sandbox payment failed ({type(error).__name__}).", file=sys.stderr)
        return 1

    print(json.dumps({
        "payment_intent_id": intent.id,
        "charge_id": intent.latest_charge,
        "status": intent.status,
    }))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
