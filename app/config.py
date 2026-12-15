from typing import Self
from urllib.parse import urlsplit

from pydantic import SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL


def http_origin(value: str, *, referer: bool = False) -> str | None:
    try:
        url = urlsplit(value)
        port = url.port
    except ValueError:
        return None
    if (url.scheme not in {"http", "https"} or not url.hostname or url.username is not None
            or url.password is not None or (not referer and (url.path not in {"", "/"} or url.query or url.fragment))):
        return None
    host = f"[{url.hostname}]" if ":" in url.hostname else url.hostname
    default_port = 443 if url.scheme == "https" else 80
    return f"{url.scheme}://{host}:{port}" if port is not None and port != default_port else f"{url.scheme}://{host}"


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
    allowed_origins: str = "http://127.0.0.1:8000,http://localhost:8000"

    @field_validator("allowed_origins")
    @classmethod
    def validate_allowed_origins(cls, value: str) -> str:
        if any(http_origin(origin.strip()) is None for origin in value.split(",")):
            raise ValueError("ALLOWED_ORIGINS must contain comma-separated HTTP or HTTPS origins")
        return value

    @property
    def demo_allowed_origins(self) -> frozenset[str]:
        return frozenset(origin for entry in self.allowed_origins.split(",") if (origin := http_origin(entry.strip())))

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
