import os
from pathlib import Path

DATABASE_PATH = Path(os.getenv("DATABASE_PATH", "data/runtime/billguard.db"))
DATA_DIR = Path(os.getenv("DATA_DIR", "data/generated"))
APPROVAL_OWNER_EMAIL = os.getenv("APPROVAL_OWNER_EMAIL", "owner@example.test")
