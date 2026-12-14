"""Tests for Microsoft Entra ID token validation and authorization.

All tokens are signed with a throw-away RSA key generated in the test and
verified through an injected key resolver. NO call is made to Microsoft Entra
ID, so these tests prove the validation logic, not live tenant connectivity.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import tempfile
import time
import unittest
from pathlib import Path

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from jwt.exceptions import PyJWKClientConnectionError

from app.auth.entra import (
    AuthServiceUnavailableError,
    EntraTokenValidator,
    TokenValidationError,
)
from app.auth.principal import Capability
from app.auth.settings import (
    AuthConfigurationError,
    AuthMode,
    AuthSettings,
)
from app.main import create_app
from app.services.repository import Repository

PROJECT_ROOT = Path(__file__).resolve().parents[2]
TENANT = "11111111-1111-1111-1111-111111111111"
CLIENT = "22222222-2222-2222-2222-222222222222"
OID = "33333333-3333-3333-3333-333333333333"
V2_ISSUER = f"https://login.microsoftonline.com/{TENANT}/v2.0"

ENV = {
    "AUTH_MODE": "entra",
    "ENTRA_TENANT_ID": TENANT,
    "ENTRA_API_CLIENT_ID": CLIENT,
    # Placeholder role/scope values for the tests only; real values are company-defined.
    "ENTRA_ROLES_READ": "Test.Read",
    "ENTRA_ROLES_WRITE": "Test.Write",
    "ENTRA_ROLES_APPROVE": "Test.Approve",
}

_PRIVATE = rsa.generate_private_key(public_exponent=65537, key_size=2048)
_OTHER = rsa.generate_private_key(public_exponent=65537, key_size=2048)
_PUBLIC_PEM = _PRIVATE.public_key().public_bytes(
    serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
)


def make_token(key=_PRIVATE, algorithm="RS256", headers=None, **overrides) -> str:
    now = int(time.time())
    claims = {
        "iss": V2_ISSUER,
        "aud": CLIENT,
        "tid": TENANT,
        "oid": OID,
        "iat": now,
        "nbf": now,
        "exp": now + 3600,
        "scp": "access_as_user",
        "preferred_username": "Owner@Example.test",
        "roles": ["Test.Read"],
    }
    claims.update(overrides)
    claims = {k: v for k, v in claims.items() if v is not None}
    return jwt.encode(claims, key, algorithm=algorithm, headers={"kid": "k1", **(headers or {})})


def make_validator(env=None) -> EntraTokenValidator:
    settings = AuthSettings.from_environment({**ENV, **(env or {})})
    return EntraTokenValidator(settings.entra, signing_key_resolver=lambda token: _PRIVATE.public_key())


class SettingsTests(unittest.TestCase):
    def test_default_mode_is_api_key(self) -> None:
        self.assertIs(AuthSettings.from_environment({}).mode, AuthMode.API_KEY)

    def test_unknown_mode_is_rejected(self) -> None:
        with self.assertRaises(AuthConfigurationError):
            AuthSettings.from_environment({"AUTH_MODE": "open"})

    def test_entra_requires_tenant_client_and_a_policy(self) -> None:
        with self.assertRaisesRegex(AuthConfigurationError, "ENTRA_TENANT_ID"):
            AuthSettings.from_environment({"AUTH_MODE": "entra"})
        with self.assertRaisesRegex(AuthConfigurationError, "at least one"):
            AuthSettings.from_environment(
                {"AUTH_MODE": "entra", "ENTRA_TENANT_ID": TENANT, "ENTRA_API_CLIENT_ID": CLIENT}
            )

    def test_guids_urls_and_skew_are_validated(self) -> None:
        for bad in (
            {"ENTRA_TENANT_ID": "not-a-guid"},
            {"ENTRA_AUTHORITY_HOST": "http://login.example.test"},
            {"ENTRA_JWKS_URI": "http://keys.example.test"},
            {"ENTRA_CLOCK_SKEW_SECONDS": "9999"},
            {"ENTRA_CLOCK_SKEW_SECONDS": "x"},
        ):
            with self.assertRaises(AuthConfigurationError, msg=str(bad)):
                AuthSettings.from_environment({**ENV, **bad})

    def test_defaults_derive_issuers_audiences_and_jwks_from_the_tenant(self) -> None:
        entra = AuthSettings.from_environment(ENV).entra
        self.assertIn(V2_ISSUER, entra.issuers)
        self.assertIn(f"https://sts.windows.net/{TENANT}/", entra.issuers)
        self.assertEqual(entra.audiences, (CLIENT, f"api://{CLIENT}"))
        self.assertEqual(
            entra.jwks_uri, f"https://login.microsoftonline.com/{TENANT}/discovery/v2.0/keys"
        )
        self.assertEqual(entra.clock_skew_seconds, 60)


class ValidatorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.validator = make_validator()

    def assertRejected(self, token: str, reason: str | None = None) -> None:
        with self.assertRaises(TokenValidationError) as raised:
            self.validator.validate(token)
        if reason:
            self.assertEqual(raised.exception.reason, reason)

    def test_valid_user_token(self) -> None:
        principal = self.validator.validate(make_token(roles=["Test.Read", "Test.Write"]))
        self.assertEqual(principal.kind, "user")
        self.assertEqual(principal.subject, OID)
        self.assertEqual(principal.identity, "Owner@Example.test")
        self.assertIn("owner@example.test", principal.emails)
        self.assertEqual(principal.capabilities, {Capability.READ, Capability.WRITE})

    def test_capabilities_come_only_from_configured_values(self) -> None:
        principal = self.validator.validate(make_token(roles=["Some.Other.Role"]))
        self.assertEqual(principal.capabilities, frozenset())

    def test_scope_policy_is_supported_when_configured(self) -> None:
        validator = make_validator({"ENTRA_SCOPES_READ": "access_as_user"})
        principal = validator.validate(make_token(roles=None))
        self.assertIn(Capability.READ, principal.capabilities)

    def test_app_only_token_is_an_app_principal(self) -> None:
        principal = self.validator.validate(
            make_token(scp=None, roles=["Test.Write"], azp=CLIENT, sub=OID, preferred_username=None)
        )
        self.assertEqual(principal.kind, "app")
        self.assertFalse(principal.is_human)
        self.assertEqual(principal.capabilities, {Capability.WRITE})

    def test_id_token_like_tokens_without_scp_are_not_access_tokens(self) -> None:
        # No scp, a user-style pairwise sub (!= oid) and roles: looks like an ID token.
        self.assertRejected(
            make_token(scp=None, roles=["Test.Write"], sub="pairwise-subject"), "not_an_access_token"
        )
        self.assertRejected(make_token(scp=None, roles=None), "not_an_access_token")
        # An explicit app marker is accepted.
        self.assertEqual(
            self.validator.validate(make_token(scp=None, roles=["Test.Read"], idtyp="app")).kind, "app"
        )

    def test_unknown_key_ids_cannot_force_repeated_key_refetches(self) -> None:
        class Key:
            def __init__(self, key_id): self.key_id, self.key = key_id, _PRIVATE.public_key()

        class FakeClient:
            def __init__(self): self.refreshes = 0
            def get_signing_keys(self, refresh=False):
                self.refreshes += 1 if refresh else 0
                return [Key("known")]

        validator = EntraTokenValidator(AuthSettings.from_environment(ENV).entra)
        validator._jwk_client = FakeClient()
        for kid in ("a", "b", "c", "d"):
            token = make_token(headers={"kid": kid})
            with self.assertRaises(TokenValidationError):
                validator.validate(token)
        self.assertEqual(validator._jwk_client.refreshes, 1)  # one refetch, not four
        self.assertEqual(validator.validate(make_token(headers={"kid": "known"})).subject, OID)

    def test_expired_not_yet_valid_and_skew(self) -> None:
        now = int(time.time())
        self.assertRejected(make_token(exp=now - 600), "expired")
        self.assertRejected(make_token(nbf=now + 600, iat=now), "not_yet_valid")
        self.validator.validate(make_token(exp=now - 30))  # inside the 60 s skew
        self.assertRejected(make_token(exp=now - 120), "expired")

    def test_wrong_audience_issuer_and_tenant(self) -> None:
        self.assertRejected(make_token(aud="someone-else"), "audience")
        self.assertRejected(make_token(iss="https://evil.example.test/v2.0"), "issuer")
        other = "44444444-4444-4444-4444-444444444444"
        self.assertRejected(make_token(tid=other), "tenant")
        self.assertRejected(make_token(tid=None), "tenant")

    def test_bad_signature(self) -> None:
        self.assertRejected(make_token(key=_OTHER), "signature")

    def test_unsigned_and_symmetric_algorithm_confusion_are_rejected(self) -> None:
        unsigned = jwt.encode({"aud": CLIENT, "iss": V2_ISSUER}, None, algorithm="none", headers={"kid": "k1"})
        self.assertRejected(unsigned, "unsupported_algorithm")
        # Classic attack: HS256 using the public key bytes as the HMAC secret.
        # PyJWT refuses to build this token, so assemble it by hand.
        def b64(data: bytes) -> str:
            return base64.urlsafe_b64encode(data).rstrip(b"=").decode()

        signing_input = (
            b64(json.dumps({"alg": "HS256", "typ": "JWT", "kid": "k1"}).encode())
            + "."
            + b64(json.dumps({"aud": CLIENT, "iss": V2_ISSUER, "tid": TENANT, "oid": OID,
                              "exp": int(time.time()) + 600}).encode())
        )
        mac = hmac.new(_PUBLIC_PEM, signing_input.encode(), hashlib.sha256).digest()
        self.assertRejected(f"{signing_input}.{b64(mac)}", "unsupported_algorithm")

    def test_missing_required_claims(self) -> None:
        for claim in ("exp", "nbf", "iat", "iss", "aud"):
            with self.subTest(claim=claim):
                token = make_token(**{claim: None})
                with self.assertRaises(TokenValidationError):
                    self.validator.validate(token)

    def test_id_tokens_and_tokens_without_oid_are_rejected(self) -> None:
        self.assertRejected(make_token(nonce="abc"), "id_token_not_accepted")
        self.assertRejected(make_token(oid=None), "missing_oid")

    def test_malformed_missing_kid_and_oversized(self) -> None:
        self.assertRejected("not-a-jwt")
        self.assertRejected("")
        self.assertRejected("a" * 20000, "token_missing_or_oversized")
        no_kid = jwt.encode({"aud": CLIENT}, _PRIVATE, algorithm="RS256")
        self.assertRejected(no_kid, "missing_kid")

    def test_key_endpoint_outage_is_not_reported_as_a_bad_token(self) -> None:
        def resolver(token: str):
            raise PyJWKClientConnectionError("offline")

        validator = EntraTokenValidator(
            AuthSettings.from_environment(ENV).entra, signing_key_resolver=resolver
        )
        with self.assertRaises(AuthServiceUnavailableError):
            validator.validate(make_token())

    def test_caller_supplied_email_claims_do_not_change_the_verified_signature(self) -> None:
        token = make_token()
        header, payload, signature = token.split(".")
        forged = jwt.encode({"preferred_username": "ceo@example.test"}, _OTHER, algorithm="RS256", headers={"kid": "k1"})
        self.assertRejected(f"{header}.{forged.split('.')[1]}.{signature}", "signature")


class ApiAuthorizationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        repository = Repository(Path(self.directory.name) / "billguard.db")
        repository.seed_from_files(PROJECT_ROOT / "data_improved")
        settings = AuthSettings.from_environment(ENV)
        self.app = create_app(
            repository=repository,
            auth_settings=settings,
            token_validator=EntraTokenValidator(
                settings.entra, signing_key_resolver=lambda token: _PRIVATE.public_key()
            ),
        )
        self.client = TestClient(self.app)
        self.addCleanup(self.client.close)

    @staticmethod
    def bearer(**overrides) -> dict[str, str]:
        return {"Authorization": f"Bearer {make_token(**overrides)}"}

    def test_no_token_is_401_with_challenge_and_api_key_is_ignored(self) -> None:
        response = self.client.get("/api/v1/customers")
        self.assertEqual(response.status_code, 401)
        self.assertIn("Bearer", response.headers["www-authenticate"])
        with_key = self.client.get("/api/v1/customers", headers={"X-API-Key": "anything"})
        self.assertEqual(with_key.status_code, 401)

    def test_invalid_token_gets_a_generic_401(self) -> None:
        response = self.client.get("/api/v1/customers", headers=self.bearer(aud="nope"))
        self.assertEqual(response.status_code, 401)
        self.assertNotIn("audience", response.text.lower())

    def test_me_works_for_a_user_with_no_capabilities(self) -> None:
        response = self.client.get("/api/v1/me", headers=self.bearer(roles=["Unmapped.Role"]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["capabilities"], [])
        self.assertEqual(self.client.get("/api/v1/customers", headers=self.bearer(roles=["Unmapped.Role"])).status_code, 403)

    def test_read_role_can_read_but_not_write(self) -> None:
        self.assertEqual(self.client.get("/api/v1/customers", headers=self.bearer()).status_code, 200)
        payload = {
            "customer_id": "C-AUTH",
            "customer_name": "Auth Test",
            "region": "r",
            "city": "c",
            "country": "x",
            "currency": "INR",
            "historical_avg_days_to_pay": 30,
        }
        denied = self.client.post("/api/v1/customers", headers=self.bearer(), json=payload)
        self.assertEqual(denied.status_code, 403)

    def test_write_is_allowed_and_the_audit_actor_is_the_verified_identity(self) -> None:
        payload = {
            "customer_id": "C-AUTH",
            "customer_name": "Auth Test",
            "region": "r",
            "city": "c",
            "country": "x",
            "currency": "INR",
            "historical_avg_days_to_pay": 30,
        }
        headers = self.bearer(roles=["Test.Read", "Test.Write"])
        created = self.client.post("/api/v1/customers", headers=headers, json=payload)
        self.assertEqual(created.status_code, 201)
        events = self.client.get("/api/v1/audit?limit=1", headers=headers).json()["items"]
        self.assertEqual(events[0]["actor"], f"user:Owner@Example.test [oid:{OID}]")

    def test_me_reports_the_verified_principal(self) -> None:
        body = self.client.get("/api/v1/me", headers=self.bearer(roles=["Test.Read"])).json()
        self.assertEqual(body["kind"], "user")
        self.assertEqual(body["subject"], OID)
        self.assertEqual(body["capabilities"], ["read"])

    def _passed_invoice(self) -> None:
        self.app.state.repository.save_prebill("INV-0001", {"decision": "passed"})

    def test_approval_records_the_verified_user_not_the_body_email(self) -> None:
        self._passed_invoice()
        headers = self.bearer(roles=["Test.Approve"])
        response = self.client.post(
            "/api/v1/invoices/INV-0001/approvals",
            headers=headers,
            json={"invoice_id": "INV-0001", "note": "ok"},  # no owner_email needed
        )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["owner_email"], "Owner@Example.test")

    def test_spoofed_owner_email_is_rejected(self) -> None:
        self._passed_invoice()
        response = self.client.post(
            "/api/v1/invoices/INV-0001/approvals",
            headers=self.bearer(roles=["Test.Approve"]),
            json={"invoice_id": "INV-0001", "owner_email": "someone.else@example.test"},
        )
        self.assertEqual(response.status_code, 403)
        approvals = self.app.state.repository.list_approvals(invoice_id="INV-0001")
        self.assertEqual(approvals, [])

    def test_matching_owner_email_is_accepted_case_insensitively(self) -> None:
        self._passed_invoice()
        response = self.client.post(
            "/api/invoices/INV-0001/approve-release",
            headers=self.bearer(roles=["Test.Approve"]),
            json={"owner_email": "owner@EXAMPLE.test"},
        )
        self.assertEqual(response.status_code, 200)

    def test_approval_needs_the_approve_capability(self) -> None:
        self._passed_invoice()
        response = self.client.post(
            "/api/v1/invoices/INV-0001/approvals",
            headers=self.bearer(roles=["Test.Read", "Test.Write"]),
            json={"invoice_id": "INV-0001"},
        )
        self.assertEqual(response.status_code, 403)

    def test_application_tokens_cannot_approve(self) -> None:
        self._passed_invoice()
        app_token = {
            "Authorization": "Bearer "
            + make_token(scp=None, roles=["Test.Approve"], azp=CLIENT, sub=OID, preferred_username=None)
        }
        response = self.client.post(
            "/api/v1/invoices/INV-0001/approvals",
            headers=app_token,
            json={"invoice_id": "INV-0001"},
        )
        self.assertEqual(response.status_code, 403)

    def test_key_endpoint_outage_returns_503(self) -> None:
        def resolver(token: str):
            raise PyJWKClientConnectionError("offline")

        settings = AuthSettings.from_environment(ENV)
        app = create_app(
            repository=self.app.state.repository,
            auth_settings=settings,
            token_validator=EntraTokenValidator(settings.entra, signing_key_resolver=resolver),
        )
        with TestClient(app) as client:
            self.assertEqual(client.get("/api/v1/customers", headers=self.bearer()).status_code, 503)

    def test_misconfigured_entra_fails_at_startup(self) -> None:
        with self.assertRaises(AuthConfigurationError):
            AuthSettings.from_environment({"AUTH_MODE": "entra"})


class RouteCoverageTests(unittest.TestCase):
    """Every business route must declare a capability and reject anonymous callers."""

    PUBLIC = {"/api/health", "/api/v1/health", "/api/v1/health/ready"}

    def _routes(self, app):
        for route in app.routes:
            path = getattr(route, "path", "")
            methods = getattr(route, "methods", None)
            if methods and path.startswith("/api/") and path not in self.PUBLIC:
                yield route

    def _app(self, **kwargs):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        return create_app(repository=Repository(Path(directory.name) / "b.db"), **kwargs)

    def test_every_route_declares_exactly_one_capability_or_is_me(self) -> None:
        app = self._app(api_key="k")
        for route in self._routes(app):
            calls = [d.call for d in route.dependant.dependencies]
            capabilities = [c.required_capability for c in calls if hasattr(c, "required_capability")]
            if route.path == "/api/v1/me":
                continue
            self.assertEqual(len(capabilities), 1, f"{route.methods} {route.path}")

    def _anonymous_statuses(self, app) -> set[int]:
        statuses = set()
        with TestClient(app) as client:
            for route in self._routes(app):
                path = route.path.replace("{invoice_id}", "INV-0001").replace("{customer_id}", "C").replace(
                    "{po_number}", "P"
                ).replace("{payment_id}", "X").replace("{activity_id}", "X")
                for method in route.methods - {"HEAD", "OPTIONS"}:
                    statuses.add(client.request(method, path, json={}).status_code)
        return statuses

    def test_anonymous_requests_are_rejected_in_api_key_mode(self) -> None:
        self.assertEqual(self._anonymous_statuses(self._app(api_key="k")), {401})

    def test_anonymous_requests_are_rejected_in_entra_mode(self) -> None:
        settings = AuthSettings.from_environment(ENV)
        app = self._app(
            auth_settings=settings,
            token_validator=EntraTokenValidator(
                settings.entra, signing_key_resolver=lambda token: _PRIVATE.public_key()
            ),
        )
        self.assertEqual(self._anonymous_statuses(app), {401})


if __name__ == "__main__":
    unittest.main()
