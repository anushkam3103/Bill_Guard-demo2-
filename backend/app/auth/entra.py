"""Microsoft Entra ID access-token validation.

Every check below must pass before a request is treated as authenticated:

* signature verified with the tenant's published signing key (RS256 only; the
  token's own ``alg`` header is never trusted to choose another algorithm),
* ``iss`` exactly matches an allowed issuer for the configured tenant,
* ``tid`` equals the configured tenant,
* ``aud`` matches one of the configured audiences,
* ``exp``, ``nbf`` and ``iat`` are present and valid (small configurable skew),
* ID tokens (which carry a ``nonce``) are rejected, and
* an object ID (``oid``) is present.

Roles and scopes are read only from the verified claims. Nothing the caller
sends in a body, query string or header other than the token is used to
establish identity.

The signing keys are fetched from the tenant's JWKS endpoint. That network call
has been exercised only through test doubles, not against a live tenant.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable

import jwt
from jwt import PyJWKClient
from jwt.exceptions import (
    ExpiredSignatureError,
    ImmatureSignatureError,
    InvalidAudienceError,
    InvalidSignatureError,
    InvalidTokenError,
    PyJWKClientConnectionError,
    PyJWKClientError,
)

from app.auth.principal import Capability, Principal
from app.auth.settings import EntraSettings

logger = logging.getLogger("billguard.auth")

MAX_TOKEN_LENGTH = 16_384
ALLOWED_ALGORITHMS = ["RS256"]
# An unknown key ID may trigger at most one signing-key refetch per interval, so an
# unauthenticated caller cannot make the server call Microsoft on every request.
MIN_KEY_REFRESH_INTERVAL_SECONDS = 60


class TokenValidationError(Exception):
    """The token is missing, malformed, expired or otherwise not acceptable (HTTP 401)."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason  # for server-side logs only; never returned to callers


class AuthServiceUnavailableError(Exception):
    """Signing keys could not be retrieved (HTTP 503), as opposed to a bad token."""


SigningKeyResolver = Callable[[str], Any]


class EntraTokenValidator:
    def __init__(
        self,
        settings: EntraSettings,
        signing_key_resolver: SigningKeyResolver | None = None,
    ):
        self.settings = settings
        self._resolver = signing_key_resolver
        self._jwk_client: PyJWKClient | None = None
        self._lock = threading.Lock()
        self._last_refresh = 0.0

    def _resolve_key(self, token: str) -> Any:
        if self._resolver is not None:
            return self._resolver(token)
        kid = jwt.get_unverified_header(token).get("kid")
        with self._lock:
            if self._jwk_client is None:
                self._jwk_client = PyJWKClient(
                    self.settings.jwks_uri,
                    cache_keys=True,
                    cache_jwk_set=True,
                    lifespan=3600,
                    timeout=10,
                )
            key = self._find_key(kid, refresh=False)
            if key is None and time.monotonic() - self._last_refresh >= (
                MIN_KEY_REFRESH_INTERVAL_SECONDS
            ):
                self._last_refresh = time.monotonic()
                key = self._find_key(kid, refresh=True)
        if key is None:
            raise PyJWKClientError("Signing key not found.")
        return key

    def _find_key(self, kid: str | None, *, refresh: bool) -> Any:
        assert self._jwk_client is not None
        for candidate in self._jwk_client.get_signing_keys(refresh=refresh):
            if candidate.key_id == kid:
                return candidate.key
        return None

    def validate(self, token: str) -> Principal:
        if not token or len(token) > MAX_TOKEN_LENGTH:
            raise TokenValidationError("token_missing_or_oversized")

        try:
            header = jwt.get_unverified_header(token)
        except InvalidTokenError:
            raise TokenValidationError("malformed_header") from None
        if header.get("alg") not in ALLOWED_ALGORITHMS:
            raise TokenValidationError("unsupported_algorithm")
        if not header.get("kid"):
            raise TokenValidationError("missing_kid")

        try:
            key = self._resolve_key(token)
        except PyJWKClientConnectionError as error:
            logger.error("Signing keys unavailable: %s", type(error).__name__)
            raise AuthServiceUnavailableError from error
        except PyJWKClientError:
            raise TokenValidationError("unknown_signing_key") from None

        try:
            claims = jwt.decode(
                token,
                key,
                algorithms=ALLOWED_ALGORITHMS,
                audience=list(self.settings.audiences),
                leeway=self.settings.clock_skew_seconds,
                options={"require": ["exp", "nbf", "iat", "iss", "aud"]},
            )
        except ExpiredSignatureError:
            raise TokenValidationError("expired") from None
        except ImmatureSignatureError:
            raise TokenValidationError("not_yet_valid") from None
        except InvalidAudienceError:
            raise TokenValidationError("audience") from None
        except InvalidSignatureError:
            raise TokenValidationError("signature") from None
        except InvalidTokenError as error:
            raise TokenValidationError(f"invalid:{type(error).__name__}") from None

        return self._principal_from_claims(claims)

    # ------------------------------------------------------------------

    def _principal_from_claims(self, claims: dict[str, Any]) -> Principal:
        settings = self.settings
        if claims.get("iss") not in settings.issuers:
            raise TokenValidationError("issuer")
        if str(claims.get("tid", "")).lower() != settings.tenant_id:
            raise TokenValidationError("tenant")
        if "nonce" in claims:
            raise TokenValidationError("id_token_not_accepted")
        subject = claims.get("oid")
        if not isinstance(subject, str) or not subject:
            raise TokenValidationError("missing_oid")

        scopes = _split_claim(claims.get("scp"))
        roles = _string_set(claims.get("roles"))
        # Delegated (signed-in user) access tokens always carry ``scp``. App-only
        # access tokens have no ``scp``, are marked ``idtyp=app`` or have
        # ``sub == oid`` (the service principal), and carry ``roles``. Anything
        # else (for example an ID token that lacks a nonce) is not an access token.
        if scopes and claims.get("idtyp") != "app":
            kind = "user"
        elif claims.get("idtyp") == "app" or (roles and claims.get("sub") == subject):
            kind = "app"
        else:
            raise TokenValidationError("not_an_access_token")

        if kind == "user":
            names = [
                str(claims[name]).strip()
                for name in ("preferred_username", "upn", "email")
                if claims.get(name)
            ]
            identity = names[0] if names else subject
            emails = frozenset(name.casefold() for name in names if "@" in name)
        else:
            identity = str(claims.get("azp") or claims.get("appid") or subject)
            emails = frozenset()

        capabilities = frozenset(
            capability
            for capability in Capability
            if _grants(settings.policies.get(capability), roles, scopes)
        )
        return Principal(
            kind=kind,
            subject=subject,
            identity=identity,
            emails=emails,
            roles=frozenset(roles),
            scopes=frozenset(scopes),
            capabilities=capabilities,
        )


def _split_claim(value: Any) -> set[str]:
    return set(value.split()) if isinstance(value, str) else set()


def _string_set(value: Any) -> set[str]:
    if isinstance(value, list):
        return {item for item in value if isinstance(item, str)}
    return set()


def _grants(policy: Any, roles: set[str], scopes: set[str]) -> bool:
    if policy is None or not policy.configured:
        return False
    return bool(roles & policy.roles) or bool(scopes & policy.scopes)
