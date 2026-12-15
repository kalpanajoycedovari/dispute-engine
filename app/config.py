from typing import Self

from pydantic import SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", hide_input_in_errors=True)

    postgres_db: str
    postgres_user: str
    postgres_password: SecretStr
    postgres_host: str = "db"
    postgres_port: int = 5432
    stripe_secret_key: SecretStr = SecretStr("")
    stripe_api_key: SecretStr = SecretStr("")
    stripe_webhook_secret: SecretStr = SecretStr("")
    reviewer_api_key_pepper: SecretStr = SecretStr("")
    demo_mode: bool = False

    @model_validator(mode="after")
    def reject_demo_stripe_credentials(self) -> Self:
        if self.demo_mode and any(secret.get_secret_value() for secret in (
            self.stripe_secret_key, self.stripe_api_key, self.stripe_webhook_secret,
        )):
            raise ValueError("Stripe credentials must be unset in demo mode")
        return self

    @field_validator("stripe_secret_key", "stripe_api_key")
    @classmethod
    def reject_live_stripe_key(cls, value: SecretStr) -> SecretStr:
        if value.get_secret_value().strip().startswith("sk_live_"):
            raise ValueError("Live Stripe keys are not allowed")
        return value

    @property
    def database_url(self) -> URL:
        return URL.create(
            "postgresql+psycopg",
            username=self.postgres_user,
            password=self.postgres_password.get_secret_value(),
            host=self.postgres_host,
            port=self.postgres_port,
            database=self.postgres_db,
            query={"options": "-c timezone=UTC"},
        )
