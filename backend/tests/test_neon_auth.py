"""Neon Managed Better Auth (JWT verification, config, and session exchange) tests."""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth.neon_auth import NeonAuthError, NeonAuthUnavailable, NeonAuthVerifier
from app.config import Settings, get_settings
from app.db.models import AuditEvent, Membership, Role, User, Workspace, WorkspaceInvitation
from app.main import app
from app.web import CONTENT_SECURITY_POLICY, csp_header

NEON_BASE = "https://ep-test-auth.neonauth.c-6.ap-southeast-1.aws.neon.tech/neondb/auth"
NEON_ORIGIN = "https://ep-test-auth.neonauth.c-6.ap-southeast-1.aws.neon.tech"
NEON_JWKS = f"{NEON_BASE}/.well-known/jwks.json"


@dataclass
class _FakeSigningKey:
    key: Any


class _StaticJwkClient:
    def __init__(self, public_jwk: dict[str, Any], *, fail_connect: bool = False) -> None:
        self._jwk = jwt.PyJWK.from_dict(public_jwk)
        self._fail_connect = fail_connect

    def get_signing_key_from_jwt(self, _token: str) -> Any:
        if self._fail_connect:
            raise jwt.PyJWKClientConnectionError("network down")
        return _FakeSigningKey(key=self._jwk.key)


def _ed25519_pair() -> tuple[Ed25519PrivateKey, dict[str, Any]]:
    priv = Ed25519PrivateKey.generate()
    pub_jwk = json.loads(jwt.algorithms.OKPAlgorithm.to_jwk(priv.public_key()))
    pub_jwk["kid"] = "neon-test-kid-1"
    pub_jwk["alg"] = "EdDSA"
    pub_jwk["use"] = "sig"
    return priv, pub_jwk


def _mint_neon_jwt(
    priv: Ed25519PrivateKey,
    *,
    sub: str = "neon-user-1",
    email: str | None = "alice@example.com",
    email_verified: bool | None = True,
    name: str | None = "Alice",
    iss: str = NEON_ORIGIN,
    aud: str | None = NEON_ORIGIN,
    exp_delta: timedelta = timedelta(minutes=15),
    banned: bool | None = None,
    kid: str = "neon-test-kid-1",
) -> str:
    now = datetime.now(UTC)
    payload: dict[str, Any] = {
        "sub": sub,
        "iss": iss,
        "iat": int(now.timestamp()),
        "exp": int((now + exp_delta).timestamp()),
    }
    if aud is not None:
        payload["aud"] = aud
    if email is not None:
        payload["email"] = email
    if email_verified is not None:
        payload["emailVerified"] = email_verified
    if name is not None:
        payload["name"] = name
    if banned is not None:
        payload["banned"] = banned
    return jwt.encode(payload, priv, algorithm="EdDSA", headers={"kid": kid})


@pytest.fixture
def neon_env(client: TestClient) -> Iterator[Callable[..., Ed25519PrivateKey]]:
    from app.api.auth import _neon_auth_verifier

    priv, pub_jwk = _ed25519_pair()

    def apply(*, fail_jwks: bool = False, **settings_updates: Any) -> Ed25519PrivateKey:
        base_updates: dict[str, Any] = {
            "neon_auth_base_url": NEON_BASE,
            "neon_auth_jwks_url": NEON_JWKS,
        }
        base_updates.update(settings_updates)
        settings = get_settings().model_copy(update=base_updates)
        jwk_client = _StaticJwkClient(pub_jwk, fail_connect=fail_jwks)
        verifier = NeonAuthVerifier(
            base_url=NEON_BASE,
            jwks_url=NEON_JWKS,
            jwk_client=jwk_client,  # type: ignore[arg-type]
        )
        app.dependency_overrides[get_settings] = lambda: settings
        app.dependency_overrides[_neon_auth_verifier] = (
            lambda: verifier if settings.neon_auth_enabled else None
        )
        return priv

    yield apply
    app.dependency_overrides.pop(get_settings, None)
    app.dependency_overrides.pop(_neon_auth_verifier, None)


def test_neon_settings_helpers_and_csp() -> None:
    plain = Settings(env="test")
    assert not plain.neon_auth_enabled
    assert plain.effective_neon_auth_jwks_url is None
    assert plain.neon_auth_origin is None
    assert csp_header(plain) == CONTENT_SECURITY_POLICY

    enabled = Settings(env="test", neon_auth_base_url=f"{NEON_BASE}/")
    assert enabled.neon_auth_enabled
    assert enabled.neon_auth_base_url == NEON_BASE
    assert enabled.effective_neon_auth_jwks_url == NEON_JWKS
    assert enabled.neon_auth_origin == NEON_ORIGIN
    assert f"'self' {NEON_ORIGIN}" in csp_header(enabled)

    insecure_prod = Settings(
        env="prod",
        cookie_secure=True,
        public_url="https://app.example.com",
        oidc_issuer="https://accounts.google.com",
        oidc_client_id="client-123",
        platform_admin_emails="admin@example.com",
        database_url="postgresql://user:pw@db.example.com/app",  # type: ignore[arg-type]
        signup_mode="invite",
        neon_auth_base_url="http://localhost:8787/auth",
    )
    assert any("NEON_AUTH_BASE_URL" in problem for problem in insecure_prod.web_problems())


def test_verifier_validates_eddsa_claims_and_rejects_tampering() -> None:
    priv, pub_jwk = _ed25519_pair()
    verifier = NeonAuthVerifier(
        base_url=NEON_BASE,
        jwks_url=NEON_JWKS,
        jwk_client=_StaticJwkClient(pub_jwk),  # type: ignore[arg-type]
    )

    valid_tok = _mint_neon_jwt(priv, email="  Alice@Example.com ", email_verified=False)
    ident = verifier.verify_token(valid_tok)
    assert ident.claims.issuer == NEON_BASE
    assert ident.claims.subject == "neon-user-1"
    assert ident.claims.email == "alice@example.com"
    assert ident.email_verified is False

    # Base-URL issuer format is also accepted when signature checks out.
    base_iss_tok = _mint_neon_jwt(priv, iss=NEON_BASE, aud=NEON_BASE)
    assert verifier.verify_token(base_iss_tok).claims.subject == "neon-user-1"

    with pytest.raises(NeonAuthError, match="issuer"):
        verifier.verify_token(_mint_neon_jwt(priv, iss="https://evil.example.com"))
    with pytest.raises(NeonAuthError, match="audience"):
        verifier.verify_token(_mint_neon_jwt(priv, aud="https://other.example.com"))
    with pytest.raises(NeonAuthError, match="disabled"):
        verifier.verify_token(_mint_neon_jwt(priv, banned=True))
    with pytest.raises(NeonAuthError, match="verified"):
        verifier.verify_token(_mint_neon_jwt(priv, exp_delta=timedelta(minutes=-5)))
    with pytest.raises(NeonAuthError, match="email"):
        verifier.verify_token(_mint_neon_jwt(priv, email=None))

    alg_none = jwt.encode(
        {"sub": "u1", "iss": NEON_ORIGIN, "email": "a@b.com", "exp": 9999999999},
        key=None,
        algorithm="none",
    )
    with pytest.raises(NeonAuthError):
        verifier.verify_token(alg_none)

    down = NeonAuthVerifier(
        base_url=NEON_BASE,
        jwks_url=NEON_JWKS,
        jwk_client=_StaticJwkClient(pub_jwk, fail_connect=True),  # type: ignore[arg-type]
    )
    with pytest.raises(NeonAuthUnavailable):
        down.verify_token(valid_tok)


def test_neon_config_and_exchange_verified_user_reads_back_me(
    client: TestClient,
    db: Session,
    neon_env: Callable[..., Ed25519PrivateKey],
    make_user: Callable[..., User],
    make_workspace: Callable[..., Workspace],
) -> None:
    assert client.get("/api/v1/auth/neon/config").json() == {"enabled": False, "base_url": None}
    assert client.post("/api/v1/auth/neon/exchange").status_code == 404

    admin = make_user("Adm")
    ws = make_workspace("ResearchTeam", {admin: Role.ADMIN})
    db.add(
        WorkspaceInvitation(
            workspace_id=ws.id,
            email="newmember@example.com",
            role=Role.ANALYST,
            token_sha256="c" * 64,
            invited_by=admin.id,
            expires_at=datetime.now(UTC) + timedelta(days=7),
        )
    )
    db.commit()

    priv = neon_env(signup_mode="invite")
    assert client.get("/api/v1/auth/neon/config").json() == {"enabled": True, "base_url": NEON_BASE}

    token = _mint_neon_jwt(
        priv,
        sub="neon-sub-42",
        email="newmember@example.com",
        email_verified=True,
        name="New Member",
    )
    exchanged = client.post("/api/v1/auth/neon/exchange", headers={"Authorization": f"Bearer {token}"})
    assert exchanged.status_code == 200, exchanged.text
    assert exchanged.json()["authenticated"] is True
    assert exchanged.json()["email_verified"] is True

    me = client.get("/api/v1/auth/me")
    assert me.status_code == 200, me.text
    body = me.json()
    assert body["email"] == "newmember@example.com"
    assert body["display_name"] == "New Member"
    workspace_ids = {m["workspace_id"] for m in body["memberships"]}
    assert str(ws.id) in workspace_ids

    # Logout + second sign-in reuses the same User and avoids duplicate personal workspaces.
    assert client.post("/api/v1/auth/logout", headers={"X-CSRF-Token": body["csrf_token"]}).status_code == 204
    assert client.get("/api/v1/auth/me").status_code == 401

    token2 = _mint_neon_jwt(
        priv,
        sub="neon-sub-42",
        email="newmember@example.com",
        email_verified=True,
        name="New Member",
    )
    ex2 = client.post("/api/v1/auth/neon/exchange", headers={"Authorization": f"Bearer {token2}"})
    assert ex2.status_code == 200
    assert client.get("/api/v1/auth/me").json()["user_id"] == body["user_id"]
    uid = uuid.UUID(body["user_id"])
    assert db.scalar(select(func.count(Membership.workspace_id)).where(Membership.user_id == uid)) == len(
        body["memberships"]
    )


def test_neon_exchange_enforces_email_verification_and_security_boundaries(
    client: TestClient,
    db: Session,
    neon_env: Callable[..., Ed25519PrivateKey],
    make_user: Callable[..., User],
    make_workspace: Callable[..., Workspace],
) -> None:
    admin = make_user("Adm")
    ws = make_workspace("InviteOnly", {admin: Role.ADMIN})
    db.add(
        WorkspaceInvitation(
            workspace_id=ws.id,
            email="unverified-victim@example.com",
            role=Role.ADMIN,
            token_sha256="d" * 64,
            invited_by=admin.id,
            expires_at=datetime.now(UTC) + timedelta(days=7),
        )
    )
    db.commit()

    # In test/prod/invite mode, unverified accounts must be denied.
    priv = neon_env(env="test", signup_mode="open", platform_admin_emails="boss@example.com")
    unverified_tok = _mint_neon_jwt(
        priv,
        sub="unver-1",
        email="unverified-victim@example.com",
        email_verified=False,
        name="Attacker",
    )
    denied = client.post("/api/v1/auth/neon/exchange", headers={"Authorization": f"Bearer {unverified_tok}"})
    assert denied.status_code == 403
    assert db.scalar(select(func.count(User.id)).where(User.oidc_subject == "unver-1")) == 0
    assert db.scalar(select(AuditEvent.event).order_by(AuditEvent.id.desc()).limit(1)) == "auth.denied"

    # Even with dev open signup, unverified accounts NEVER claim platform_admin or accept invitations.
    neon_env(env="dev", signup_mode="open", platform_admin_emails="boss@example.com")
    admin_spoof_tok = _mint_neon_jwt(priv, sub="unver-boss", email="boss@example.com", email_verified=False)
    spoof_res = client.post(
        "/api/v1/auth/neon/exchange",
        headers={"Authorization": f"Bearer {admin_spoof_tok}"},
    )
    assert spoof_res.status_code == 403

    open_res = client.post(
        "/api/v1/auth/neon/exchange",
        headers={"Authorization": f"Bearer {unverified_tok}"},
    )
    assert open_res.status_code == 200
    me = client.get("/api/v1/auth/me").json()
    assert str(ws.id) not in {m["workspace_id"] for m in me["memberships"]}
    assert me["is_platform_admin"] is False

    # Cross-origin browser request and JWKS outage errors are cleanly rejected.
    cross = client.post(
        "/api/v1/auth/neon/exchange",
        headers={"Authorization": f"Bearer {unverified_tok}", "Origin": "https://evil.example"},
    )
    assert cross.status_code == 403

    neon_env(fail_jwks=True)
    outage = client.post("/api/v1/auth/neon/exchange", headers={"Authorization": f"Bearer {unverified_tok}"})
    assert outage.status_code == 503
