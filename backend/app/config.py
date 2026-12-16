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
 
APPROVAL_OWNER_EMAIL = os.getenv(
    "APPROVAL_OWNER_EMAIL", "owner@example.test"
)
API_KEY = os.getenv("BILLGUARD_API_KEY")
 
 
class FoundryConfigurationError(RuntimeError):
    """Raised when required Azure AI Foundry settings are missing."""
 
 
@dataclass(frozen=True)
class FoundrySettings:
    endpoint: str
    api_key: str = field(repr=False)
    high_deployment: str
    low_deployment: str
 
 
def get_foundry_settings() -> FoundrySettings:
    """Load Azure AI Foundry v1 settings on demand."""
    load_dotenv(dotenv_path=PROJECT_ROOT / ".env", override=False)
 
    required_variables = (
        "AZURE_AI_FOUNDRY_ENDPOINT",
        "AZURE_AI_FOUNDRY_KEY",
        "AZURE_AI_FOUNDRY_HIGH_DEPLOYMENT",
        "AZURE_AI_FOUNDRY_LOW_DEPLOYMENT",
    )
 
    values: dict[str, str] = {}
    missing: list[str] = []
 
    for name in required_variables:
        value = os.getenv(name)
        if value and value.strip():
            values[name] = value.strip()
        else:
            missing.append(name)
 
    if missing:
        raise FoundryConfigurationError(
            "Azure AI Foundry configuration is missing: "
            + ", ".join(missing)
        )
 
    return FoundrySettings(
        endpoint=values["AZURE_AI_FOUNDRY_ENDPOINT"].rstrip("/") + "/",
        api_key=values["AZURE_AI_FOUNDRY_KEY"],
        high_deployment=values["AZURE_AI_FOUNDRY_HIGH_DEPLOYMENT"],
        low_deployment=values["AZURE_AI_FOUNDRY_LOW_DEPLOYMENT"],
    )