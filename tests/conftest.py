"""Shared test fixtures.

Auth fixtures (throwaway keys generated at test time; nothing secret is stored in the repo):
  rsa_private_key   session-scoped RSA private key (cryptography object)
  jwks              JWKS dict with its public key (kid TEST_KID, alg RS256)
  oidc_env          writes the JWKS to a tmp file and sets TG_AUTH_MODE=oidc + TG_OIDC_* (+ an
                    explicit TG_CORS_ORIGINS) via monkeypatch; returns a dict with issuer,
                    audience, jwks_file
  make_token        make_token(roles=("viewer",), **claims) -> signed JWT string. A claim set to
                    None (roles=None too) is removed. Extra controls: _key (signing key),
                    _alg, _headers (JWT header fields such as {"kid": "other"}).
"""

from __future__ import annotations

import json
import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

TEST_ISSUER = "https://idp.test/realms/traceguard"
TEST_AUDIENCE = "traceguard"
TEST_KID = "test-key-1"
TEST_CORS_ORIGIN = "http://localhost:5173"

_OIDC_VARS = ("TG_OIDC_JWKS_URL", "TG_OIDC_ALGORITHMS", "TG_OIDC_ROLES_CLAIM", "TG_OIDC_ROLE_MAP",
              "TG_OIDC_LEEWAY_S", "TG_OIDC_SUBJECT_CLAIM", "TG_OIDC_NAME_CLAIM", "TG_DEV_ROLE")


@pytest.fixture(scope="session")
def rsa_private_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def public_jwk(private_key, kid: str, alg: str = "RS256") -> dict:
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(private_key.public_key()))
    return {**jwk, "kid": kid, "alg": alg, "use": "sig"}


@pytest.fixture(scope="session")
def jwks(rsa_private_key) -> dict:
    return {"keys": [public_jwk(rsa_private_key, TEST_KID)]}


@pytest.fixture()
def oidc_env(tmp_path, monkeypatch, jwks):
    from traceguard import auth

    path = tmp_path / "jwks.json"
    path.write_text(json.dumps(jwks), encoding="utf-8")
    for name in _OIDC_VARS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("TG_AUTH_MODE", "oidc")
    monkeypatch.setenv("TG_OIDC_ISSUER", TEST_ISSUER)
    monkeypatch.setenv("TG_OIDC_AUDIENCE", TEST_AUDIENCE)
    monkeypatch.setenv("TG_OIDC_JWKS_FILE", str(path))
    monkeypatch.setenv("TG_CORS_ORIGINS", TEST_CORS_ORIGIN)
    auth.reset_default_authenticator()
    yield {"issuer": TEST_ISSUER, "audience": TEST_AUDIENCE, "jwks_file": str(path)}
    auth.reset_default_authenticator()


@pytest.fixture()
def make_token(rsa_private_key):
    def make(roles=("viewer",), *, _key=None, _alg="RS256", _headers=None, **claims) -> str:
        now = int(time.time())
        payload = {"iss": TEST_ISSUER, "aud": TEST_AUDIENCE, "sub": "user-123",
                   "preferred_username": "test.user", "iat": now, "nbf": now,
                   "exp": now + 300, "roles": None if roles is None else list(roles)}
        payload.update(claims)
        payload = {k: v for k, v in payload.items() if v is not None}
        headers = {"kid": TEST_KID, **(_headers or {})}
        return jwt.encode(payload, _key if _key is not None else rsa_private_key,
                          algorithm=_alg, headers=headers)
    return make
