from __future__ import annotations

import sys
from typing import Any

from app.database.config import (
    DatabaseConfigurationError,
    DatabaseProvider,
    DatabaseSettings,
)
from app.database.connection import (
    DatabaseConnectionError,
    DatabaseConnectionFactory,
)

GENERIC_CHECK_ERROR = (
    "Azure SQL connectivity check failed; verify the mssql-python driver, "
    "authentication, network, and database access."
)


def verify_connection(
    settings: DatabaseSettings,
    connection_factory: DatabaseConnectionFactory | None = None,
) -> None:
    if settings.provider is not DatabaseProvider.SQLSERVER:
        raise DatabaseConfigurationError(
            "Azure SQL connectivity check requires DATABASE_PROVIDER=sqlserver."
        )

    factory = connection_factory or DatabaseConnectionFactory(settings)
    connection: Any | None = None
    cursor: Any | None = None
    check_failed = False

    try:
        connection = factory.connect()
        cursor = connection.cursor()
        cursor.execute("SELECT 1")
        row = cursor.fetchone()
        check_failed = row is None or row[0] != 1
    except (DatabaseConfigurationError, DatabaseConnectionError):
        raise
    except Exception:
        check_failed = True
    finally:
        if cursor is not None:
            try:
                cursor.close()
            except Exception:
                check_failed = True
        if connection is not None:
            try:
                connection.close()
            except Exception:
                check_failed = True

    if check_failed:
        raise DatabaseConnectionError(GENERIC_CHECK_ERROR)


def main() -> int:
    try:
        settings = DatabaseSettings.from_environment()
        verify_connection(settings)
    except (DatabaseConfigurationError, DatabaseConnectionError) as error:
        driver_type = getattr(error, "driver_error_type", None)
        detail = f" (driver error type: {driver_type})" if driver_type else ""
        print(
            f"Azure SQL connection verification failed: {error}{detail}",
            file=sys.stderr,
        )
        return 1

    print("Azure SQL connection verification succeeded.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
