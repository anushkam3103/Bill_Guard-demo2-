"""Environment-driven authentication settings.

No company role names, tenant IDs or policies are hard-coded. In ``entra`` mode
every value below must be supplied by the deployment (see
docs/entra_authentication.md for where each value comes from).
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Mapping

from app.auth.principal import Capability

_GUID = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)
DEFAULT_AUTHORITY_HOST = "https://login.microsoftonline.com"
MAX_CLOCK_SKEW_SECONDS = 300


class AuthConfigurationError(RuntimeError):
    """Raised when authentication settings are missing or unsafe."""


class AuthMode(str, Enum):
    API_KEY = "api_key"
    ENTRA = "entra"


@dataclass(frozen=True)
class CapabilityPolicy:
    """Token values that grant one capability (``roles`` and/or ``scp`` values)."""

    roles: frozenset[str] = frozenset()
    scopes: frozenset[str] = frozenset()

    @property
    def configured(self) -> bool:
        return bool(self.roles or self.scopes)


@dataclass(frozen=True)
class EntraSettings:
    tenant_id: str
    client_id: str
    audiences: tuple[str, ...]
    issuers: tuple[str, ...]
    jwks_uri: str
    clock_skew_seconds: int
    policies: Mapping[Capability, CapabilityPolicy] = field(default_factory=dict)


@dataclass(frozen=True)
class AuthSettings:
    mode: AuthMode
    entra: EntraSettings | None = None

    @classmethod
    def from_environment(cls, environ: Mapping[str, str] | None = None) -> AuthSettings:
        env = os.environ if environ is None else environ
        mode_value = env.get("AUTH_MODE", "api_key").strip().lower() or "api_key"
        try:
            mode = AuthMode(mode_value)
        except ValueError:
            raise AuthConfigurationError("AUTH_MODE must be 'api_key' or 'entra'.") from None
        if mode is AuthMode.API_KEY:
            return cls(mode=mode)
        return cls(mode=mode, entra=_entra_settings(env))


def _csv(value: str) -> tuple[str, ...]:
    return tuple(item.strip() for item in value.split(",") if item.strip())


def _https(name: str, value: str) -> str:
    if not value.startswith("https://"):
        raise AuthConfigurationError(f"{name} must be an https:// URL.")
    return value


def _entra_settings(env: Mapping[str, str]) -> EntraSettings:
    tenant = env.get("ENTRA_TENANT_ID", "").strip()
    client = env.get("ENTRA_API_CLIENT_ID", "").strip()
    missing = [
        name
        for name, value in (("ENTRA_TENANT_ID", tenant), ("ENTRA_API_CLIENT_ID", client))
        if not value
    ]
    if missing:
        raise AuthConfigurationError(
            "Entra authentication requires: " + ", ".join(missing) + "."
        )
    for name, value in (("ENTRA_TENANT_ID", tenant), ("ENTRA_API_CLIENT_ID", client)):
        if not _GUID.match(value):
            raise AuthConfigurationError(f"{name} must be a GUID.")

    tenant, client = tenant.lower(), client.lower()
    host = _https(
        "ENTRA_AUTHORITY_HOST",
        (env.get("ENTRA_AUTHORITY_HOST", "").strip() or DEFAULT_AUTHORITY_HOST).rstrip("/"),
    )
    audiences = _csv(env.get("ENTRA_AUDIENCES", "")) or (client, f"api://{client}")
    issuers = _csv(env.get("ENTRA_ISSUERS", "")) or (
        f"{host}/{tenant}/v2.0",  # v2.0 tokens
        f"https://sts.windows.net/{tenant}/",  # v1.0 tokens
    )
    for issuer in issuers:
        _https("ENTRA_ISSUERS", issuer)
    jwks_uri = _https(
        "ENTRA_JWKS_URI",
        env.get("ENTRA_JWKS_URI", "").strip() or f"{host}/{tenant}/discovery/v2.0/keys",
    )

    skew_value = env.get("ENTRA_CLOCK_SKEW_SECONDS", "60").strip() or "60"
    try:
        skew = int(skew_value)
    except ValueError:
        skew = -1
    if not 0 <= skew <= MAX_CLOCK_SKEW_SECONDS:
        raise AuthConfigurationError(
            f"ENTRA_CLOCK_SKEW_SECONDS must be an integer from 0 to {MAX_CLOCK_SKEW_SECONDS}."
        )

    policies: dict[Capability, CapabilityPolicy] = {}
    for capability in Capability:
        suffix = capability.name
        policies[capability] = CapabilityPolicy(
            roles=frozenset(_csv(env.get(f"ENTRA_ROLES_{suffix}", ""))),
            scopes=frozenset(_csv(env.get(f"ENTRA_SCOPES_{suffix}", ""))),
        )
    if not any(policy.configured for policy in policies.values()):
        raise AuthConfigurationError(
            "Entra authentication requires at least one of ENTRA_ROLES_READ, "
            "ENTRA_ROLES_WRITE, ENTRA_ROLES_APPROVE (or the matching ENTRA_SCOPES_*). "
            "Without them every request would be denied."
        )
    return EntraSettings(
        tenant_id=tenant,
        client_id=client,
        audiences=audiences,
        issuers=issuers,
        jwks_uri=jwks_uri,
        clock_skew_seconds=skew,
        policies=policies,
    )
