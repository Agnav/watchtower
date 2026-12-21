from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="WATCHTOWER_")

    database_url: str = "postgresql+asyncpg://watchtower:watchtower@localhost:5432/watchtower"
    redis_url: str = "redis://localhost:6379/0"
    admin_token: str | None = None
    master_key: str | None = None
    local_demo: bool = False


settings = Settings()
