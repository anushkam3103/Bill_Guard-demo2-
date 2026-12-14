from __future__ import annotations

import sqlite3
import re
from pathlib import Path
from typing import Any

from app.database.config import (
    DatabaseConfigurationError,
    DatabaseProvider,
    DatabaseSettings,
    SqlServerAuthentication,
)


class DatabaseConnectionError(RuntimeError):
    """Raised when a database connection cannot be established safely."""

    def __init__(self, message: str, *, driver_error_type: str | None = None):
        super().__init__(message)
        self.driver_error_type = driver_error_type


class DatabaseConnectionFactory:
    """Create DB-API connections for the configured provider."""

    def __init__(self, settings: DatabaseSettings):
        self.settings = settings

    def connect(self, *, sqlite_path: Path | None = None) -> Any:
        if self.settings.provider is DatabaseProvider.SQLITE:
            path = sqlite_path or self.settings.sqlite_path
            connection = sqlite3.connect(path, timeout=30)
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys = ON")
            return connection

        return self._connect_sqlserver()

    def _connect_sqlserver(self) -> Any:
        host = self.settings.sqlserver_host
        database = self.settings.sqlserver_database
        if not host or not database:
            raise DatabaseConfigurationError(
                "SQL Server connection requires AZURE_SQL_SERVER and "
                "AZURE_SQL_DATABASE."
            )
        authentication = self.settings.sqlserver_authentication
        if authentication is None:
            raise DatabaseConfigurationError(
                "SQL Server connection requires AZURE_SQL_AUTHENTICATION."
            )

        connection_string = (
            f"Server={self._odbc_value('tcp:' + host + ',1433')};"
            f"Database={self._odbc_value(database)};"
            "Encrypt=yes;"
            "TrustServerCertificate=no;"
        )
        if authentication is SqlServerAuthentication.MANAGED_IDENTITY:
            connection_string += "Authentication=ActiveDirectoryMSI;"
        elif authentication is SqlServerAuthentication.ACTIVE_DIRECTORY_INTERACTIVE:
            connection_string += "Authentication=ActiveDirectoryInteractive;"
        else:
            raise DatabaseConfigurationError(
                "Unsupported SQL Server authentication configuration."
            )

        if (
            authentication is SqlServerAuthentication.MANAGED_IDENTITY
            and self.settings.managed_identity_client_id
        ):
            connection_string += (
                "UID="
                + self._odbc_value(self.settings.managed_identity_client_id)
                + ";"
            )

        driver: Any = None
        driver_import_failure: str | None = None
        try:
            import mssql_python as driver
        except ImportError:
            driver_import_failure = "missing"
        except Exception:
            driver_import_failure = "load"

        if driver_import_failure == "missing":
            raise DatabaseConnectionError(
                "SQL Server connections require the mssql-python package."
            )
        if driver_import_failure == "load":
            raise DatabaseConnectionError(
                "The mssql-python driver could not be loaded."
            )

        connection: Any = None
        connection_error_type: str | None = None
        try:
            connection = driver.connect(
                connection_string,
                timeout=30,
                autocommit=False,
            )
        except Exception as error:
            error_type = type(error).__name__
            connection_error_type = (
                error_type
                if re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,63}", error_type)
                else "DriverError"
            )

        if connection_error_type is not None:
            raise DatabaseConnectionError(
                "SQL Server connection failed; verify the driver package, network, "
                "and authentication configuration.",
                driver_error_type=connection_error_type,
            )
        return connection

    @staticmethod
    def _odbc_value(value: str) -> str:
        """Brace-quote ODBC values so delimiters cannot alter the connection string."""
        return "{" + value.replace("}", "}}") + "}"
