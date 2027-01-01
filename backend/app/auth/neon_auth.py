"""Verification of Neon Managed Better Auth JWTs via JWKS."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from typing import Any
from urllib.parse import urlsplit

import jwt

from app.auth.oidc import IdentityClaims
from app.config import Settings

# Neon Managed Better Auth signs session JWTs with EdDSA (Ed25519). Allow only asymmetric JWS
# algorithms so algorithm-confusion attacks are structurally impossible.
ALLOWED_NEON_JWT_ALGS: tuple[str, ...] = ("EdDSA", "ES256", "RS256")
_MAX_JWT_CHARS = 8192


class NeonAuthError(Exception):
    """The Neon Auth token was malformed, expired, revoked, or failed verification."""


class NeonAuthUnavailable(Exception):
    """The Neon Auth JWKS endpoint could not be reached."""


@dataclass(frozen=True, slots=True)
class NeonIdentity:
    claims: IdentityClaims
    email_verified: bool
    role: str | None = None


class NeonAuthVerifier:
    """Verifies JWTs issued by `auth.token()` against the branch's JWKS endpoint."""

    def __init__(
        self,
        *,
        base_url: str,
        jwks_url: str,
        http_timeout_seconds: float = 10.0,
        jwk_client: jwt.PyJWKClient | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.jwks_url = jwks_url.rstrip("/")
        parsed = urlsplit(self.base_url)
        origin = f"{parsed.scheme}://{parsed.netloc}" if parsed.scheme and parsed.netloc else self.base_url
        # Live Neon Auth JWTs carry `iss` and `aud` as the origin, while docs/configs use the full base URL.
        self.expected_issuers = frozenset({self.base_url, origin})
        self._jwk_client = jwk_client or jwt.PyJWKClient(
            self.jwks_url,
            cache_keys=True,
            lifespan=300,
            timeout=int(max(1.0, http_timeout_seconds)),
        )

    def verify_token(self, token: str) -> NeonIdentity:
        raw = token.strip()
        if not raw or len(raw) > _MAX_JWT_CHARS:
            raise NeonAuthError("Missing or malformed Neon Auth token")

        try:
            signing_key = self._jwk_client.get_signing_key_from_jwt(raw)
        except jwt.PyJWKClientConnectionError as exc:
            raise NeonAuthUnavailable("Neon Auth JWKS endpoint could not be reached") from exc
        except jwt.PyJWKClientError as exc:
            raise NeonAuthError("Signing key could not be resolved for Neon Auth token") from exc
        except jwt.PyJWTError as exc:
            raise NeonAuthError("Malformed Neon Auth token") from exc

        try:
            payload: dict[str, Any] = jwt.decode(
                raw,
                signing_key.key,
                algorithms=list(ALLOWED_NEON_JWT_ALGS),
                leeway=60,
                options={"require": ["sub", "exp", "iss"], "verify_aud": False},
            )
        except jwt.PyJWTError as exc:
            raise NeonAuthError("Neon Auth token could not be verified") from exc

        iss = payload.get("iss")
        if not isinstance(iss, str) or iss.rstrip("/") not in self.expected_issuers:
            raise NeonAuthError("Neon Auth token issuer mismatch")

        if "aud" in payload and payload["aud"] is not None:
            aud = payload["aud"]
            valid_aud = (
                (isinstance(aud, str) and aud.rstrip("/") in self.expected_issuers)
                or (
                    isinstance(aud, list)
                    and any(
                        isinstance(item, str) and item.rstrip("/") in self.expected_issuers
                        for item in aud
                    )
                )
            )
            if not valid_aud:
                raise NeonAuthError("Neon Auth token audience mismatch")

        if payload.get("banned") is True:
            raise NeonAuthError("Account is disabled")

        sub = payload.get("sub")
        if not isinstance(sub, str) or not sub.strip():
            raise NeonAuthError("Neon Auth token is missing a subject")

        raw_email = payload.get("email")
        if not isinstance(raw_email, str):
            raise NeonAuthError("Neon Auth token is missing an email address")
        email = raw_email.strip().lower()
        if "@" not in email or any(ch.isspace() for ch in email):
            raise NeonAuthError("Neon Auth token carries an invalid email address")

        email_verified = payload.get("emailVerified") is True or payload.get("email_verified") is True
        raw_name = payload.get("name")
        name = raw_name.strip() if isinstance(raw_name, str) and raw_name.strip() else email.split("@", 1)[0]
        raw_role = payload.get("role")
        role = raw_role.strip() if isinstance(raw_role, str) and raw_role.strip() else None

        return NeonIdentity(
            claims=IdentityClaims(issuer=self.base_url, subject=sub.strip(), email=email, name=name),
            email_verified=email_verified,
            role=role,
        )


@lru_cache(maxsize=8)
def _cached_verifier(base_url: str, jwks_url: str, timeout: float) -> NeonAuthVerifier:
    return NeonAuthVerifier(base_url=base_url, jwks_url=jwks_url, http_timeout_seconds=timeout)


def get_neon_auth_verifier(settings: Settings) -> NeonAuthVerifier | None:
    if not settings.neon_auth_base_url or not settings.effective_neon_auth_jwks_url:
        return None
    return _cached_verifier(
        settings.neon_auth_base_url,
        settings.effective_neon_auth_jwks_url,
        settings.oidc_http_timeout_seconds,
    )
