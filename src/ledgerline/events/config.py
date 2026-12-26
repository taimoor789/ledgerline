from pydantic_settings import BaseSettings, SettingsConfigDict


class EventSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="LEDGERLINE_", env_file=".env", extra="ignore", env_ignore_empty=True
    )

    events_database_url: str
    kafka_servers: str = "localhost:19092"
