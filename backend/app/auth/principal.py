"""The verified caller, as established by the authentication layer."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


class Capability(str, Enum):
    """Coarse API permissions. Mapping to company role names is configuration."""

    READ = "read"
    WRITE = "write"
    APPROVE = "approve"


@dataclass(frozen=True)
class Principal:
    """Identity taken only from a verified token (or the dev API key)."""

    kind: str  # "user", "app" or "api_key"
    subject: str  # Entra object ID (oid) or "api-key"
    identity: str  # primary display identity (UPN/e-mail) or client ID
    emails: frozenset[str] = field(default_factory=frozenset)  # lower-case
    roles: frozenset[str] = field(default_factory=frozenset)
    scopes: frozenset[str] = field(default_factory=frozenset)
    capabilities: frozenset[Capability] = field(default_factory=frozenset)

    @property
    def is_human(self) -> bool:
        return self.kind == "user"

    @property
    def audit_actor(self) -> str:
        """Short, stable string stored in audit trails (<= 200 characters)."""
        if self.kind == "api_key":
            return "api-key"
        label = "user" if self.kind == "user" else "app"
        return f"{label}:{self.identity[:120]} [oid:{self.subject[:64]}]"

    def can(self, capability: Capability) -> bool:
        return capability in self.capabilities


API_KEY_PRINCIPAL = Principal(
    kind="api_key",
    subject="api-key",
    identity="api-key",
    capabilities=frozenset(Capability),
)
