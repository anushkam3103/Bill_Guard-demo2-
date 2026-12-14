from __future__ import annotations

import os
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Mapping

from app.config import DATABASE_PATH, PROJECT_ROOT


class DatabaseConfigurationError(RuntimeError):
    """Raised when database provider settings are invalid or incomplete."""


class DatabaseProvider(str, Enum):
    SQLITE = "sqlite"
    SQLSERVER = "sqlserver"


class SqlServerAuthentication(str, Enum):
    MANAGED_IDENTITY = "managed_identity"
    ACTIVE_DIRECTORY_INTERACTIVE = "active_directory_interactive"


@dataclass(frozen=True, repr=False)
class DatabaseSettings:
    provider: DatabaseProvider
    sqlite_path: Path
    sqlserver_authentication: SqlServerAuthentication | None = None
    sqlserver_host: str | None = None
    sqlserver_database: str | None = None
    managed_identity_client_id: str | None = None

    def __repr__(self) -> str:
        return f"DatabaseSettings(provider={self.provider.value!r})"

    @classmethod
    def from_environment(
        cls, environ: Mapping[str, str] | None = None
    ) -> DatabaseSettings:
        environment = os.environ if environ is None else environ
        provider_value = environment.get("DATABASE_PROVIDER", "sqlite").strip().lower()
        try:
            provider = DatabaseProvider(provider_value)
        except ValueError:
            raise DatabaseConfigurationError(
                "DATABASE_PROVIDER must be 'sqlite' or 'sqlserver'."
            ) from None

        configured_path = environment.get("DATABASE_PATH")
        sqlite_path = Path(configured_path) if configured_path else DATABASE_PATH
        if not sqlite_path.is_absolute():
            sqlite_path = PROJECT_ROOT / sqlite_path

        if provider is DatabaseProvider.SQLITE:
            return cls(provider=provider, sqlite_path=sqlite_path)

        authentication_value = environment.get("AZURE_SQL_AUTHENTICATION", "").strip()
        host = environment.get("AZURE_SQL_SERVER", "").strip()
        database = environment.get("AZURE_SQL_DATABASE", "").strip()
        missing = []
        if not authentication_value:
            missing.append("AZURE_SQL_AUTHENTICATION")
        if not host:
            missing.append("AZURE_SQL_SERVER")
        if not database:
            missing.append("AZURE_SQL_DATABASE")
        if missing:
            raise DatabaseConfigurationError(
                "SQL Server configuration is incomplete; set "
                + " and ".join(missing)
                + "."
            )

        try:
            authentication = SqlServerAuthentication(authentication_value.lower())
        except ValueError:
            raise DatabaseConfigurationError(
                "AZURE_SQL_AUTHENTICATION must be 'managed_identity' or "
                "'active_directory_interactive'."
            ) from None

        client_id = environment.get("AZURE_SQL_MANAGED_IDENTITY_CLIENT_ID", "").strip()
        if (
            authentication is SqlServerAuthentication.ACTIVE_DIRECTORY_INTERACTIVE
            and client_id
        ):
            raise DatabaseConfigurationError(
                "AZURE_SQL_MANAGED_IDENTITY_CLIENT_ID can only be used with "
                "managed_identity authentication."
            )

        return cls(
            provider=provider,
            sqlite_path=sqlite_path,
            sqlserver_authentication=authentication,
            sqlserver_host=host,
            sqlserver_database=database,
            managed_identity_client_id=(
                client_id or None
                if authentication is SqlServerAuthentication.MANAGED_IDENTITY
                else None
            ),
        )
