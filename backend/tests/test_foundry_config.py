from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.config import FoundryConfigurationError, get_foundry_settings
from app.main import create_app
from app.services.repository import Repository


class FoundryConfigurationTests(unittest.TestCase):
    def test_root_dotenv_values_load_and_process_values_take_precedence(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            project_root = Path(directory)
            (project_root / ".env").write_text(
                "\n".join(
                    (
                        "AZURE_AI_FOUNDRY_ENDPOINT=dotenv-endpoint",
                        "AZURE_AI_FOUNDRY_KEY=dotenv-key",
                        "AZURE_AI_FOUNDRY_DEPLOYMENT=dotenv-deployment",
                        "AZURE_AI_FOUNDRY_API_VERSION=dotenv-version",
                    )
                ),
                encoding="utf-8",
            )
            with (
                patch("app.config.PROJECT_ROOT", project_root),
                patch.dict(
                    os.environ,
                    {"AZURE_AI_FOUNDRY_ENDPOINT": "process-endpoint"},
                    clear=True,
                ),
            ):
                settings = get_foundry_settings()

        self.assertEqual(settings.endpoint, "process-endpoint")
        self.assertEqual(settings.api_key, "dotenv-key")
        self.assertEqual(settings.deployment, "dotenv-deployment")
        self.assertEqual(settings.api_version, "dotenv-version")
        self.assertNotIn("dotenv-key", repr(settings))

    def test_missing_values_raise_error_listing_names_not_values(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with (
                patch("app.config.PROJECT_ROOT", Path(directory)),
                patch.dict(os.environ, {}, clear=True),
            ):
                with self.assertRaises(FoundryConfigurationError) as raised:
                    get_foundry_settings()

        message = str(raised.exception)
        self.assertIn("AZURE_AI_FOUNDRY_ENDPOINT", message)
        self.assertIn("AZURE_AI_FOUNDRY_KEY", message)
        self.assertNotIn("dotenv-key", message)

    def test_application_starts_without_foundry_settings(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with (
                patch("app.config.PROJECT_ROOT", Path(directory)),
                patch.dict(os.environ, {}, clear=True),
            ):
                repository = Repository(Path(directory) / "billguard.db")
                application = create_app(repository=repository, api_key="test-key")
                with TestClient(application) as client:
                    response = client.get("/api/v1/health")

        self.assertEqual(response.status_code, 200)


if __name__ == "__main__":
    unittest.main()
