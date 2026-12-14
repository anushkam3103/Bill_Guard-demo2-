"""Environment-backed Azure configuration for document intelligence."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv


ROOT_ENV_FILE = Path(__file__).resolve().parents[2] / ".env"


class ConfigurationError(ValueError):
    """Raised when required Azure settings are not configured."""


@dataclass(frozen=True)
class AzureSettings:
    document_intelligence_endpoint: str
    document_intelligence_key: str
    storage_connection_string: str
    storage_container: str

    @classmethod
    def from_environment(cls) -> AzureSettings:
        # Explicit shell settings take precedence over values in the local .env file.
        load_dotenv(dotenv_path=ROOT_ENV_FILE, override=False)
        names = {
            "document_intelligence_endpoint": "AZURE_DOCUMENT_INTELLIGENCE_ENDPOINT",
            "document_intelligence_key": "AZURE_DOCUMENT_INTELLIGENCE_KEY",
            "storage_connection_string": "AZURE_STORAGE_CONNECTION_STRING",
            "storage_container": "AZURE_STORAGE_CONTAINER",
        }
        values = {field: os.getenv(name, "").strip() for field, name in names.items()}
        missing = [name for field, name in names.items() if not values[field]]
        if missing:
            raise ConfigurationError(
                "Missing required environment variables: " + ", ".join(missing)
            )
        return cls(**values)
