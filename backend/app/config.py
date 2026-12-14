import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _project_path(name: str, default: str) -> Path:
    """Resolve relative data paths from the project root, not the shell's cwd."""
    path = Path(os.getenv(name, default))
    return path if path.is_absolute() else PROJECT_ROOT / path


DATA_DIR = _project_path("DATA_DIR", "data_improved")
DATABASE_PATH = _project_path(
    "DATABASE_PATH", str(DATA_DIR / "runtime" / "billguard.db")
)
APPROVAL_OWNER_EMAIL = os.getenv("APPROVAL_OWNER_EMAIL", "owner@example.test")
API_KEY = os.getenv("BILLGUARD_API_KEY")


class FoundryConfigurationError(RuntimeError):
    """Raised when required Azure AI Foundry settings are missing."""


@dataclass(frozen=True)
class FoundrySettings:
    endpoint: str
    api_key: str = field(repr=False)
    deployment: str
    api_version: str


def get_foundry_settings() -> FoundrySettings:
    """Load Foundry settings on demand, preferring process variables to .env."""
    load_dotenv(dotenv_path=PROJECT_ROOT / ".env", override=False)

    required_variables = (
        "AZURE_AI_FOUNDRY_ENDPOINT",
        "AZURE_AI_FOUNDRY_KEY",
        "AZURE_AI_FOUNDRY_DEPLOYMENT",
        "AZURE_AI_FOUNDRY_API_VERSION",
    )
    values: dict[str, str] = {}
    missing: list[str] = []
    for name in required_variables:
        value = os.getenv(name)
        if value:
            values[name] = value
        else:
            missing.append(name)

    if missing:
        raise FoundryConfigurationError(
            "Azure AI Foundry configuration is missing: " + ", ".join(missing)
        )

    return FoundrySettings(
        endpoint=values["AZURE_AI_FOUNDRY_ENDPOINT"],
        api_key=values["AZURE_AI_FOUNDRY_KEY"],
        deployment=values["AZURE_AI_FOUNDRY_DEPLOYMENT"],
        api_version=values["AZURE_AI_FOUNDRY_API_VERSION"],
    )
