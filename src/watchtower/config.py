from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="WATCHTOWER_")

    database_url: str = "postgresql+asyncpg://watchtower:watchtower@localhost:5432/watchtower"
    redis_url: str = "redis://localhost:6379/0"
    database_pool_size: int = Field(default=5, ge=1, le=100)
    database_pool_max_overflow: int = Field(default=10, ge=0, le=100)
    workos_api_key: str | None = None
    workos_client_id: str | None = None
    workos_redirect_uri: str = "http://localhost:8000/auth/callback"
    workos_frontend_url: str = "http://localhost:5173/"
    workos_cookie_password: str | None = None
    workos_issuer: str | None = None
    workos_jwks_url: str | None = None
    session_cookie_secure: bool = False
    master_key: str | None = None
    local_demo: bool = False
    max_request_bytes: int = Field(default=1_048_576, ge=1024, le=16_777_216)
    submission_rate_limit: int = Field(default=60, ge=1, le=100_000)
    submission_rate_window_s: int = Field(default=60, ge=1, le=86_400)
    markup_bps: int = Field(default=2_000, ge=0, le=100_000)
    platform_fee_per_step_micros: int = Field(default=0, ge=0, le=9_000_000_000_000_000)
    max_model_attempts: int = Field(default=3, ge=1, le=10)
    max_tool_attempts: int = Field(default=3, ge=1, le=10)
    retry_base_s: float = Field(default=1, gt=0, le=60)
    retry_cap_s: float = Field(default=30, gt=0, le=600)
    openai_api_key: str | None = None
    openai_base_url: str | None = None
    gemini_api_key: str | None = None
    otel_exporter_otlp_endpoint: str | None = None
    payload_retention_days: int = Field(default=30, ge=1, le=3650)
    fake_failure_probability: float = Field(default=0, ge=0, le=1)
    fake_latency_s: float = Field(default=0, ge=0, le=60)
    fake_seed: int = 0
    fake_tool_calls_enabled: bool = False
    worker_lease_s: float = Field(default=60, gt=0, le=3600)
    sweeper_interval_s: float = Field(default=15, gt=0, le=3600)

    @model_validator(mode="after")
    def validate_workos_configuration(self) -> "Settings":
        credentials = (
            self.workos_api_key,
            self.workos_client_id,
            self.workos_cookie_password,
            self.workos_issuer,
        )
        if any(credentials) and not all(credentials):
            raise ValueError(
                "WorkOS API key, client ID, cookie password, and issuer must be configured together"
            )
        return self


settings = Settings()
