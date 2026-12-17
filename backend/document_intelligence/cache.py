"""Disk cache so the same PDF is never sent to Azure Document Intelligence twice.

Why: on the S0 tier every analyzed page is billed, so re-running a PDF we
already analyzed wastes money.

How it works:
  * The cache key includes the blob name, document type, PDF bytes, optional
    extraction context, and CACHE_VERSION.
  * Same PDF + same version  -> cache hit  -> no Azure call, no cost.
  * PDF content changed       -> new hash   -> cache miss -> Azure is called.
  * Extraction rules changed  -> bump CACHE_VERSION -> old results are ignored.
  * Customer data changed      -> new context hash -> old mappings are ignored.

Settings (all optional, set in .env):
  DI_CACHE_ENABLED=true|false   (default true)
  DI_CACHE_DIR=some/folder      (default <project>/.cache/document_intelligence)
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import tempfile
from pathlib import Path

from document_intelligence.models import DocumentAnalysisResponse

logger = logging.getLogger(__name__)

# Bump this number whenever the extraction logic (regex patterns, field rules)
# changes, so results cached by the old logic are not reused.
CACHE_VERSION = "1"

DEFAULT_CACHE_DIR = (
    Path(__file__).resolve().parent.parent / ".cache" / "document_intelligence"
)

_FALSE_VALUES = {"0", "false", "no", "off"}


class AnalysisCache:
    """Stores finished DocumentAnalysisResponse objects as small JSON files."""

    def __init__(
        self,
        cache_dir: Path | str | None = None,
        enabled: bool | None = None,
    ) -> None:
        if cache_dir is None:
            env_dir = os.getenv("DI_CACHE_DIR", "").strip()
            cache_dir = env_dir or DEFAULT_CACHE_DIR
        self._dir = Path(cache_dir)
        if enabled is None:
            flag = os.getenv("DI_CACHE_ENABLED", "true").strip().lower()
            enabled = flag not in _FALSE_VALUES
        self._enabled = enabled

    @property
    def enabled(self) -> bool:
        return self._enabled

    def _path_for(
        self,
        blob_name: str,
        document_type: str,
        pdf_bytes: bytes,
        context: bytes,
    ) -> Path:
        pdf_hash = hashlib.sha256(pdf_bytes).hexdigest()
        context_hash = hashlib.sha256(context).hexdigest()
        key = hashlib.sha256(
            f"{CACHE_VERSION}|{document_type}|{blob_name}|{pdf_hash}|{context_hash}".encode()
        ).hexdigest()[:24]
        readable = re.sub(r"[^A-Za-z0-9_.-]", "_", blob_name)[:80]
        return self._dir / f"{readable}.{key}.json"

    def get(
        self,
        blob_name: str,
        document_type: str,
        pdf_bytes: bytes,
        context: bytes = b"",
    ) -> DocumentAnalysisResponse | None:
        """Return the saved result, or None if there is none (or it is broken)."""
        if not self._enabled:
            return None
        path = self._path_for(blob_name, document_type, pdf_bytes, context)
        try:
            return DocumentAnalysisResponse.model_validate_json(
                path.read_text(encoding="utf-8")
            )
        except (OSError, ValueError):
            # Missing file, unreadable file, or corrupt JSON: treat as a miss.
            return None

    def put(
        self,
        blob_name: str,
        document_type: str,
        pdf_bytes: bytes,
        response: DocumentAnalysisResponse,
        context: bytes = b"",
    ) -> None:
        """Save a result. Never raises: a cache problem must not break the API."""
        if not self._enabled:
            return
        path = self._path_for(blob_name, document_type, pdf_bytes, context)
        tmp_name: str | None = None
        try:
            self._dir.mkdir(parents=True, exist_ok=True)
            # Write to a temp file first, then rename, so a crash never
            # leaves a half-written cache file behind.
            with tempfile.NamedTemporaryFile(
                "w",
                encoding="utf-8",
                dir=self._dir,
                suffix=".tmp",
                delete=False,
            ) as handle:
                tmp_name = handle.name
                handle.write(response.model_dump_json(indent=2))
            os.replace(tmp_name, path)
            tmp_name = None
        except OSError as error:
            logger.warning(
                "Document analysis cache write failed (%s)",
                type(error).__name__,
            )
        finally:
            if tmp_name:
                try:
                    os.unlink(tmp_name)
                except OSError as error:
                    logger.warning(
                        "Could not remove temporary document cache file (%s)",
                        type(error).__name__,
                    )
