from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from ledgerline.ledger.concurrency import Strategy


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="LEDGERLINE_", env_file=".env", extra="ignore", env_ignore_empty=True
    )

    database_url: str
    pool_min_size: int = 2
    pool_max_size: int = 10
    client_id: str = "default"
    transfer_strategy: Strategy = Strategy.LOCKING
    max_attempts: int = 5
    # The agent is off unless both are set.
    agent_database_url: str | None = None
    anthropic_api_key: SecretStr | None = None
    # Millionths of a dollar. The total never resets.
    llm_daily_budget_micro_usd: int = 1_000_000
    llm_total_budget_micro_usd: int = 9_000_000
    # Where to send traces, e.g. http://localhost:4318. Unset: nothing is sent.
    otlp_endpoint: str | None = None
    # Agent requests are always traced; this is for everything else.
    trace_sample_percent: int = Field(default=10, ge=0, le=100)
    sentry_dsn: str | None = None
