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
    # Public site: only the calls listed in api/access.py work.
    public_demo: bool = False
    # SHA-256 of the key that writes need. Unset: anyone who can reach the API can write.
    api_key_sha256: str | None = Field(default=None, pattern=r"^[0-9a-fA-F]{64}$")
    # Proxies in front of the API that add to X-Forwarded-For. 0: ignore that header.
    trusted_proxies: int = Field(default=0, ge=0, le=5)
    # A header the host always overwrites with the visitor's address, e.g. cf-connecting-ip.
    # Used instead of counting proxies. Only safe if nobody can reach the API around that host.
    client_ip_header: str | None = None
    # Visitors' practice accounts, in a database of their own. Unset: no demo bank.
    practice_database_url: str | None = None
    # Nothing new is saved there once it reaches this size.
    practice_max_mb: int = 300
    # Websites whose pages may call the API, separated by commas.
    web_origins: str = ""
