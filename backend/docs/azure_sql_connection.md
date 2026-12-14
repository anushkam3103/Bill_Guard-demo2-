# Azure SQL connectivity

The backend's SQLite provider remains the default. SQL Server authentication must be selected explicitly; the connection factory does not switch authentication methods.

## Non-secret configuration

Set these variables in the process environment or hosting configuration:

| Variable | Purpose |
|---|---|
| `DATABASE_PROVIDER` | Set to `sqlserver` for this check; `sqlite` remains the default. |
| `AZURE_SQL_SERVER` | SQL Server host name. |
| `AZURE_SQL_DATABASE` | Database name. |
| `AZURE_SQL_AUTHENTICATION` | `active_directory_interactive` for local Windows development, or `managed_identity` when hosted with an Azure identity. |
| `AZURE_SQL_MANAGED_IDENTITY_CLIENT_ID` | Optional; set only for a user-assigned managed identity. Omit for system-assigned identity and local interactive sign-in. |

`DATABASE_PATH` is optional and applies only to SQLite; it does not select or configure SQL Server.

Do not configure SQL usernames or passwords. Do not place access tokens or connection strings in application settings.

## Local Windows development

Use mssql-python's `active_directory_interactive` Microsoft Entra sign-in. It supports browser-based sign-in and MFA without the application collecting a password. On Windows, mssql-python uses its bundled driver components; a separate system installation of Microsoft ODBC Driver 18 is not required. The package supports Python 3.10 and later.

From the `backend` directory, configure the variables with your approved server/database values and run:

```powershell
$env:DATABASE_PROVIDER = "sqlserver"
$env:AZURE_SQL_AUTHENTICATION = "active_directory_interactive"
$env:AZURE_SQL_SERVER = "<server>.database.windows.net"
$env:AZURE_SQL_DATABASE = "<database>"
python -m scripts.check_azure_sql_connection
```

The driver displays its interactive sign-in prompt. Do not set `AZURE_SQL_MANAGED_IDENTITY_CLIENT_ID` for this mode.

## Azure-hosted application

Set `DATABASE_PROVIDER=sqlserver` and `AZURE_SQL_AUTHENTICATION=managed_identity` in the hosting configuration. Enable a system-assigned or user-assigned identity on the Azure host.

- **System-assigned:** omit `AZURE_SQL_MANAGED_IDENTITY_CLIENT_ID`.
- **User-assigned:** set `AZURE_SQL_MANAGED_IDENTITY_CLIENT_ID` to that identity's client ID.

The mssql-python connection uses Microsoft Entra Managed Identity authentication, encrypted transport, and certificate validation. It does not use a SQL login or password.

## Azure SQL access and network requirements

- Configure a Microsoft Entra administrator for the Azure SQL logical server.
- Provision the selected Entra user/managed identity as a database principal and grant only the database permissions required. The check runs `SELECT 1`; future Repository operations will require separately reviewed data permissions.
- Permit the hosting environment's outbound connection to the SQL endpoint on TCP 1433. Confirm firewall rules or private endpoint routing and DNS as applicable.
- For a user-assigned identity, ensure the identity is enabled on the host and the configured client ID matches it.

## Verify connectivity

The script uses the centralized settings and connection factory, executes only `SELECT 1`, closes its cursor and connection, and returns a non-zero exit code on failure. It does not initialize the Repository, run migrations, or write data. Automated tests mock the connection and never contact Azure.

To confirm the Python package is installed without displaying connection details, run:

```powershell
python -c "import mssql_python; print(mssql_python.__version__)"
```

The package includes the driver components it needs; no separate system ODBC Driver installation is required on Windows.

## Common failures

- **Missing configuration:** check that provider, server, database, and authentication mode are set. Errors identify missing variable names, not values.
- **`mssql_python` import or load error:** install the declared `mssql-python` dependency in the active Python environment and verify that its bundled native components can load.
- **Interactive sign-in failure:** use this mode only on Windows and complete the driver sign-in prompt with an approved Entra account. Do not use Managed Identity from a developer laptop.
- **Managed Identity failure:** confirm the Azure identity is enabled, the correct identity mode/client ID is selected, and the identity exists as a database principal.
- **Timeout or network error:** check outbound TCP 1433, firewall/private endpoint rules, DNS, and routing.
- **Login or database access error:** verify the Entra administrator/principal configuration and least-privilege database access.

Never diagnose by printing the connection string, credentials, or access token. The application returns sanitized connection errors.

## References

- [Microsoft Python Driver for SQL Server (mssql-python)](https://learn.microsoft.com/en-us/sql/connect/python/mssql-python/python-sql-driver-mssql-python?view=sql-server-ver17)
- [Microsoft Entra authentication with mssql-python](https://learn.microsoft.com/en-us/sql/connect/python/mssql-python/entra-authentication?view=sql-server-ver17)
- [Install mssql-python](https://learn.microsoft.com/en-us/sql/connect/python/mssql-python/installation?view=sql-server-ver17)
