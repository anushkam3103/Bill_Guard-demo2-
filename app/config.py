from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


# Kept the environment-backed configuration here with defaults for local development.
class Settings(BaseSettings):
    # to keep these app settings together so environment variables can override local defaults.
    app_env: str = "development"
    database_url: str = "sqlite:///./data/runtime/billguard.db"
    agent_mode: str = "mock"
    azure_openai_endpoint: str = ""
    azure_openai_api_key: str = ""
    azure_openai_api_version: str = "2024-10-21"
    azure_openai_deployment: str = ""
    approval_owner_email: str = "owner@example.test"
    test_inbox_domain: str = "example.test"
    session_secret: str = "development-only-change-me"

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")



@lru_cache
# read and cache the settings so environment values are consistent across the app.
def get_settings() -> Settings:
    return Settings()
