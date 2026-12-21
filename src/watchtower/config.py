from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="WATCHTOWER_")

    database_url: str = "postgresql+asyncpg://watchtower:watchtower@localhost:5432/watchtower"
    redis_url: str = "redis://localhost:6379/0"
    admin_token: str | None = None
    master_key: str | None = None
    local_demo: bool = False
    max_request_bytes: int = Field(default=1_048_576, ge=1024, le=16_777_216)
    submission_rate_limit: int = Field(default=60, ge=1, le=100_000)
    submission_rate_window_s: int = Field(default=60, ge=1, le=86_400)
    markup_bps: int = Field(default=2_000, ge=0, le=100_000)
    platform_fee_per_step_micros: int = Field(default=1_000, ge=0, le=9_000_000_000_000_000)


settings = Settings()
