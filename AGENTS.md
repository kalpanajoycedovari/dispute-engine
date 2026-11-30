# Standing project rules

Follow these rules in every task in this repository.

- Use Python 3.12, FastAPI, PostgreSQL, SQLAlchemy 2, Alembic, pytest, and Docker Compose.
- Store money as integer minor units (for example, pence or cents) with a currency code. Never use floats for money.
- Never hardcode secrets. Read all keys from environment variables. Git-ignore `.env` and provide a `.env.example` with placeholder values only.
- Use Stripe test mode only. Reject any key starting with `sk_live_`.
- Verify Stripe webhook signatures before processing events. Make every webhook handler idempotent by storing processed event IDs. Receiving the same event twice must never create duplicate records or side effects.
- Put `merchant_id` on every table that holds merchant data. Scope every query against merchant data by `merchant_id`.
- Never store full card numbers, CVC, or full customer addresses. Mask emails in logs and keep all personally identifiable information out of log messages.
- Ship every feature with tests. Run the tests before declaring a task done.
- Keep changes small and work on one feature per task. At the end of each task, explain in plain English what changed and why.
- Ask the user before pushing to GitHub, deleting files outside this folder, or installing anything globally.
