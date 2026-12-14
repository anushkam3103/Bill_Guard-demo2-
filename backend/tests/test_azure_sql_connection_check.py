from __future__ import annotations

import io
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

from app.database.config import (
    DatabaseConfigurationError,
    DatabaseProvider,
    DatabaseSettings,
    SqlServerAuthentication,
)
from app.database.connection import DatabaseConnectionError, DatabaseConnectionFactory
from scripts.check_azure_sql_connection import main, verify_connection


class AzureSqlConnectionCheckTests(unittest.TestCase):
    @staticmethod
    def sqlserver_settings() -> DatabaseSettings:
        return DatabaseSettings(
            provider=DatabaseProvider.SQLSERVER,
            sqlite_path=Path("unused.db"),
            sqlserver_authentication=SqlServerAuthentication.MANAGED_IDENTITY,
            sqlserver_host="example.database.windows.net",
            sqlserver_database="BillGuard",
        )

    def test_success_runs_only_select_one_and_closes_resources(self) -> None:
        cursor = Mock()
        cursor.fetchone.return_value = (1,)
        connection = Mock()
        connection.cursor.return_value = cursor
        factory = Mock(spec=DatabaseConnectionFactory)
        factory.connect.return_value = connection

        verify_connection(self.sqlserver_settings(), factory)

        cursor.execute.assert_called_once_with("SELECT 1")
        cursor.close.assert_called_once_with()
        connection.close.assert_called_once_with()
        connection.commit.assert_not_called()
        connection.rollback.assert_not_called()

    def test_query_failure_is_sanitized_and_resources_are_closed(self) -> None:
        cursor = Mock()
        cursor.execute.side_effect = RuntimeError("access_token=secret-value")
        connection = Mock()
        connection.cursor.return_value = cursor
        factory = Mock(spec=DatabaseConnectionFactory)
        factory.connect.return_value = connection

        with self.assertRaises(DatabaseConnectionError) as raised:
            verify_connection(self.sqlserver_settings(), factory)

        self.assertEqual(
            str(raised.exception),
            "Azure SQL connectivity check failed; verify the mssql-python driver, "
            "authentication, network, and database access.",
        )
        self.assertIsNone(raised.exception.__context__)
        self.assertIsNone(raised.exception.__cause__)
        self.assertNotIn("secret-value", str(raised.exception))
        cursor.close.assert_called_once_with()
        connection.close.assert_called_once_with()

    def test_refuses_sqlite_without_opening_a_connection(self) -> None:
        settings = DatabaseSettings(
            provider=DatabaseProvider.SQLITE,
            sqlite_path=Path("unused.db"),
        )
        factory = Mock(spec=DatabaseConnectionFactory)

        with self.assertRaisesRegex(
            DatabaseConfigurationError, "DATABASE_PROVIDER=sqlserver"
        ):
            verify_connection(settings, factory)

        factory.connect.assert_not_called()

    def test_cli_refuses_sqlite_provider(self) -> None:
        settings = DatabaseSettings(
            provider=DatabaseProvider.SQLITE,
            sqlite_path=Path("unused.db"),
        )
        stderr = io.StringIO()

        with (
            patch(
                "scripts.check_azure_sql_connection.DatabaseSettings.from_environment",
                return_value=settings,
            ),
            patch(
                "scripts.check_azure_sql_connection.DatabaseConnectionFactory"
            ) as factory_class,
            redirect_stderr(stderr),
        ):
            exit_code = main()

        self.assertEqual(exit_code, 1)
        self.assertIn("DATABASE_PROVIDER=sqlserver", stderr.getvalue())
        factory_class.assert_not_called()

    def test_cli_reports_success_for_a_mocked_connection(self) -> None:
        cursor = Mock()
        cursor.fetchone.return_value = (1,)
        connection = Mock()
        connection.cursor.return_value = cursor
        factory = Mock(spec=DatabaseConnectionFactory)
        factory.connect.return_value = connection
        stdout = io.StringIO()

        with (
            patch(
                "scripts.check_azure_sql_connection.DatabaseSettings.from_environment",
                return_value=self.sqlserver_settings(),
            ),
            patch(
                "scripts.check_azure_sql_connection.DatabaseConnectionFactory",
                return_value=factory,
            ),
            redirect_stdout(stdout),
        ):
            exit_code = main()

        self.assertEqual(exit_code, 0)
        self.assertEqual(
            stdout.getvalue().strip(),
            "Azure SQL connection verification succeeded.",
        )
        cursor.execute.assert_called_once_with("SELECT 1")
        connection.close.assert_called_once_with()

    def test_cli_failure_output_does_not_expose_driver_details(self) -> None:
        cursor = Mock()
        cursor.execute.side_effect = RuntimeError("PWD=secret-value")
        connection = Mock()
        connection.cursor.return_value = cursor
        factory = Mock(spec=DatabaseConnectionFactory)
        factory.connect.return_value = connection
        stderr = io.StringIO()

        with (
            patch(
                "scripts.check_azure_sql_connection.DatabaseSettings.from_environment",
                return_value=self.sqlserver_settings(),
            ),
            patch(
                "scripts.check_azure_sql_connection.DatabaseConnectionFactory",
                return_value=factory,
            ),
            redirect_stderr(stderr),
        ):
            exit_code = main()

        self.assertEqual(exit_code, 1)
        self.assertIn("connectivity check failed", stderr.getvalue())
        self.assertNotIn("secret-value", stderr.getvalue())
        self.assertNotIn("PWD=", stderr.getvalue())
        connection.close.assert_called_once_with()

    def test_cli_reports_only_driver_exception_type(self) -> None:
        factory = Mock(spec=DatabaseConnectionFactory)
        factory.connect.side_effect = DatabaseConnectionError(
            "SQL Server connection failed.",
            driver_error_type="OperationalError",
        )
        stderr = io.StringIO()

        with (
            patch(
                "scripts.check_azure_sql_connection.DatabaseSettings.from_environment",
                return_value=self.sqlserver_settings(),
            ),
            patch(
                "scripts.check_azure_sql_connection.DatabaseConnectionFactory",
                return_value=factory,
            ),
            redirect_stderr(stderr),
        ):
            exit_code = main()

        self.assertEqual(exit_code, 1)
        self.assertIn("driver error type: OperationalError", stderr.getvalue())
        self.assertNotIn("connection string", stderr.getvalue().lower())


if __name__ == "__main__":
    unittest.main()
