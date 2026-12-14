from __future__ import annotations

import logging
import sys
import tempfile
import traceback
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app.database.config import (
    DatabaseConfigurationError,
    DatabaseProvider,
    DatabaseSettings,
    SqlServerAuthentication,
)
from app.database.connection import (
    DatabaseConnectionError,
    DatabaseConnectionFactory,
)
from app.services.repository import Repository


class DatabaseConfigurationTests(unittest.TestCase):
    @staticmethod
    def sqlserver_environment(
        authentication: str = "managed_identity",
        *,
        client_id: str | None = None,
    ) -> dict[str, str]:
        environment = {
            "DATABASE_PROVIDER": "sqlserver",
            "AZURE_SQL_SERVER": "example.database.windows.net",
            "AZURE_SQL_DATABASE": "BillGuard",
            "AZURE_SQL_AUTHENTICATION": authentication,
        }
        if client_id:
            environment["AZURE_SQL_MANAGED_IDENTITY_CLIENT_ID"] = client_id
        return environment

    def test_sqlite_is_the_default_provider(self) -> None:
        settings = DatabaseSettings.from_environment({})

        self.assertIs(settings.provider, DatabaseProvider.SQLITE)

    def test_explicit_sqlite_uses_a_temporary_database(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database_path = Path(directory) / "local.db"
            settings = DatabaseSettings.from_environment(
                {
                    "DATABASE_PROVIDER": "sqlite",
                    "DATABASE_PATH": str(database_path),
                }
            )
            factory = DatabaseConnectionFactory(settings)
            connection = factory.connect()
            try:
                self.assertEqual(
                    connection.execute("PRAGMA foreign_keys").fetchone()[0], 1
                )
            finally:
                connection.close()

            repository = Repository(database_path)
            self.assertEqual(repository.path, database_path)

    def test_sqlite_repository_preserves_row_and_transaction_behavior(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            repository = Repository(Path(directory) / "local.db")
            with repository.connection() as connection:
                connection.execute(
                    "CREATE TABLE connection_test (value TEXT NOT NULL)"
                )
                connection.execute(
                    "INSERT INTO connection_test(value) VALUES(?)", ("committed",)
                )

            with self.assertRaisesRegex(RuntimeError, "rollback test"):
                with repository.connection() as connection:
                    connection.execute(
                        "INSERT INTO connection_test(value) VALUES(?)",
                        ("rolled back",),
                    )
                    raise RuntimeError("rollback test")

            with repository.connection() as connection:
                row = connection.execute(
                    "SELECT value FROM connection_test"
                ).fetchone()

            self.assertEqual(row["value"], "committed")

    def test_sqlserver_provider_is_recognized_with_managed_identity_settings(self) -> None:
        settings = DatabaseSettings.from_environment(
            self.sqlserver_environment(client_id="managed-identity-id")
        )

        self.assertIs(settings.provider, DatabaseProvider.SQLSERVER)
        self.assertIs(
            settings.sqlserver_authentication,
            SqlServerAuthentication.MANAGED_IDENTITY,
        )
        self.assertEqual(
            settings.managed_identity_client_id, "managed-identity-id"
        )
        self.assertNotIn("managed-identity-id", repr(settings))

    def test_interactive_authentication_is_explicit(self) -> None:
        settings = DatabaseSettings.from_environment(
            self.sqlserver_environment("active_directory_interactive")
        )

        self.assertIs(
            settings.sqlserver_authentication,
            SqlServerAuthentication.ACTIVE_DIRECTORY_INTERACTIVE,
        )
        self.assertIsNone(settings.managed_identity_client_id)

    def test_missing_sqlserver_authentication_fails_clearly(self) -> None:
        environment = self.sqlserver_environment()
        del environment["AZURE_SQL_AUTHENTICATION"]

        with self.assertRaisesRegex(
            DatabaseConfigurationError, "AZURE_SQL_AUTHENTICATION"
        ):
            DatabaseSettings.from_environment(environment)

    def test_invalid_sqlserver_authentication_fails_without_echoing_input(self) -> None:
        environment = self.sqlserver_environment("credential-value")

        with self.assertRaises(DatabaseConfigurationError) as raised:
            DatabaseSettings.from_environment(environment)

        self.assertIn("AZURE_SQL_AUTHENTICATION", str(raised.exception))
        self.assertNotIn("credential-value", str(raised.exception))

    def test_interactive_authentication_rejects_managed_identity_client_id(self) -> None:
        with self.assertRaisesRegex(
            DatabaseConfigurationError, "only be used with managed_identity"
        ):
            DatabaseSettings.from_environment(
                self.sqlserver_environment(
                    "active_directory_interactive",
                    client_id="managed-identity-id",
                )
            )

    def test_missing_sqlserver_configuration_fails_without_fallback(self) -> None:
        with self.assertRaises(DatabaseConfigurationError) as raised:
            DatabaseSettings.from_environment({"DATABASE_PROVIDER": "sqlserver"})

        self.assertIn("AZURE_SQL_AUTHENTICATION", str(raised.exception))
        self.assertIn("AZURE_SQL_SERVER", str(raised.exception))
        self.assertIn("AZURE_SQL_DATABASE", str(raised.exception))

    def test_invalid_provider_fails_without_echoing_input(self) -> None:
        with self.assertRaises(DatabaseConfigurationError) as raised:
            DatabaseSettings.from_environment(
                {"DATABASE_PROVIDER": "credential-value"}
            )

        self.assertIn("DATABASE_PROVIDER", str(raised.exception))
        self.assertNotIn("credential-value", str(raised.exception))

    def test_sqlserver_connection_uses_managed_identity_without_logging_secrets(self) -> None:
        settings = DatabaseSettings.from_environment(
            self.sqlserver_environment(client_id="managed-identity-id")
        )
        captured: list[str] = []
        fake_driver = SimpleNamespace(
            connect=lambda connection_string, **kwargs: captured.append(
                connection_string
            )
            or object()
        )

        with patch.dict(sys.modules, {"mssql_python": fake_driver}):
            connection = DatabaseConnectionFactory(settings).connect()

        self.assertIsNotNone(connection)
        self.assertIn("Authentication=ActiveDirectoryMSI", captured[0])
        self.assertIn("Encrypt=yes", captured[0])
        self.assertIn("TrustServerCertificate=no", captured[0])
        self.assertIn("UID={managed-identity-id}", captured[0])
        self.assertNotIn("PWD=", captured[0])
        self.assertNotIn("Driver=", captured[0])
        self.assertNotIn("managed-identity-id", repr(settings))

    def test_system_assigned_identity_omits_uid(self) -> None:
        settings = DatabaseSettings.from_environment(self.sqlserver_environment())
        captured: list[str] = []
        fake_driver = SimpleNamespace(
            connect=lambda connection_string, **kwargs: captured.append(
                connection_string
            )
            or object()
        )

        with patch.dict(sys.modules, {"mssql_python": fake_driver}):
            DatabaseConnectionFactory(settings).connect()

        self.assertIn("Authentication=ActiveDirectoryMSI", captured[0])
        self.assertNotIn("UID=", captured[0])
        self.assertNotIn("PWD=", captured[0])
        self.assertNotIn("Driver=", captured[0])

    def test_interactive_connection_uses_no_username_or_password(self) -> None:
        settings = DatabaseSettings.from_environment(
            self.sqlserver_environment("active_directory_interactive")
        )
        captured: list[str] = []
        fake_driver = SimpleNamespace(
            connect=lambda connection_string, **kwargs: captured.append(
                connection_string
            )
            or object()
        )

        with patch.dict(sys.modules, {"mssql_python": fake_driver}):
            DatabaseConnectionFactory(settings).connect()

        self.assertIn("Authentication=ActiveDirectoryInteractive", captured[0])
        self.assertNotIn("UID=", captured[0])
        self.assertNotIn("PWD=", captured[0])
        self.assertNotIn("Driver=", captured[0])

    def test_missing_mssql_python_fails_with_a_safe_message(self) -> None:
        settings = DatabaseSettings.from_environment(self.sqlserver_environment())

        with patch.dict(sys.modules, {"mssql_python": None}):
            with self.assertRaisesRegex(
                DatabaseConnectionError,
                "require the mssql-python package",
            ) as raised:
                DatabaseConnectionFactory(settings).connect()

        self.assertIsNone(raised.exception.__context__)
        self.assertIsNone(raised.exception.__cause__)

    def test_mssql_python_load_failure_is_sanitized(self) -> None:
        settings = DatabaseSettings.from_environment(self.sqlserver_environment())
        original_import = __import__

        def fail_driver_import(name, *args, **kwargs):
            if name == "mssql_python":
                raise OSError("native load failed: access_token=secret-value")
            return original_import(name, *args, **kwargs)

        with patch("builtins.__import__", side_effect=fail_driver_import):
            with self.assertRaises(DatabaseConnectionError) as raised:
                DatabaseConnectionFactory(settings).connect()

        self.assertEqual(
            str(raised.exception), "The mssql-python driver could not be loaded."
        )
        self.assertIsNone(raised.exception.__context__)
        self.assertIsNone(raised.exception.__cause__)
        self.assertNotIn(
            "secret-value", "".join(traceback.format_exception(raised.exception))
        )

    def test_sqlserver_connection_errors_are_sanitized(self) -> None:
        settings = DatabaseSettings.from_environment(
            self.sqlserver_environment()
        )
        class FakeDriverError(Exception):
            pass

        def fail_connection(*_args, **_kwargs):
            raise FakeDriverError("PWD=credential-value")

        fake_driver = SimpleNamespace(Error=FakeDriverError, connect=fail_connection)
        logger = logging.getLogger("app.database.connection")
        captured_logs: list[str] = []

        class CaptureHandler(logging.Handler):
            def emit(self, record: logging.LogRecord) -> None:
                captured_logs.append(record.getMessage())

        handler = CaptureHandler()
        previous_level = logger.level
        logger.addHandler(handler)
        logger.setLevel(logging.DEBUG)
        with (
            patch.dict(sys.modules, {"mssql_python": fake_driver}),
        ):
            try:
                with self.assertRaises(DatabaseConnectionError) as raised:
                    DatabaseConnectionFactory(settings).connect()
            finally:
                logger.removeHandler(handler)
                logger.setLevel(previous_level)

        self.assertEqual(
            str(raised.exception),
            "SQL Server connection failed; verify the driver package, network, and "
            "authentication configuration.",
        )
        self.assertEqual(raised.exception.driver_error_type, "FakeDriverError")
        self.assertIsNone(raised.exception.__context__)
        self.assertIsNone(raised.exception.__cause__)
        self.assertNotIn(
            "credential-value",
            "".join(traceback.format_exception(raised.exception)),
        )
        self.assertNotIn("credential-value", "\n".join(captured_logs))

    def test_unexpected_sqlserver_connection_errors_are_sanitized(self) -> None:
        settings = DatabaseSettings.from_environment(self.sqlserver_environment())

        def fail_connection(*_args, **_kwargs):
            raise RuntimeError("native driver detail: access_token=secret-value")

        fake_driver = SimpleNamespace(Error=Exception, connect=fail_connection)
        with patch.dict(sys.modules, {"mssql_python": fake_driver}):
            with self.assertRaises(DatabaseConnectionError) as raised:
                DatabaseConnectionFactory(settings).connect()

        self.assertEqual(
            str(raised.exception),
            "SQL Server connection failed; verify the driver package, network, and "
            "authentication configuration.",
        )
        self.assertEqual(raised.exception.driver_error_type, "RuntimeError")
        self.assertIsNone(raised.exception.__context__)
        self.assertIsNone(raised.exception.__cause__)
        self.assertNotIn(
            "secret-value", "".join(traceback.format_exception(raised.exception))
        )

    def test_repository_refuses_sqlserver_instead_of_using_sqlite(self) -> None:
        settings = self.sqlserver_environment()
        with patch.dict("os.environ", settings, clear=True):
            with self.assertRaisesRegex(
                DatabaseConfigurationError, "not included until the next"
            ):
                Repository()


if __name__ == "__main__":
    unittest.main()
