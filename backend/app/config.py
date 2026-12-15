import os
from pathlib import Path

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
