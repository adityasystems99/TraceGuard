import json
import logging
import time
from typing import Annotated

import httpx
import jwt
import pytest
from conftest import TEST_AUDIENCE, TEST_ISSUER, TEST_KID, public_jwk
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from traceguard import auth
from traceguard.auth import (
    Authenticator,
    AuthError,
    AuthUnavailable,
    JWKSCache,
    OIDCConfig,
    Principal,
    extract_roles,
    require_role,
)
from traceguard.settings import ConfigError


@pytest.fixture(scope="module")
def other_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture(autouse=True)
def dev_env(monkeypatch):
    for name in ("TG_ENV", "TG_AUTH_MODE", "TG_CORS_ORIGINS", "TG_DEV_ROLE"):
        monkeypatch.delenv(name, raising=False)
    auth.reset_default_authenticator()
    yield
    auth.reset_default_authenticator()


def make_app() -> FastAPI:
    app = FastAPI()

    @app.get("/view")
    def view(p: auth.ViewerPrincipal):
        return p.to_dict()

    @app.post("/act")
    def act(p: Annotated[Principal, Depends(require_role("operator"))]):
        return {"by": p.subject}

    auth.add_me_route(app)
    return app


def call(path, token=None, method="get", app=None):
    client = TestClient(app or make_app())
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    return getattr(client, method)(path, headers=headers)


# ---------- token validation over HTTP ----------

def test_valid_token(oidc_env, make_token):
    r = call("/view", make_token(roles=["viewer"]))
    assert r.status_code == 200
    assert r.json() == {"subject": "user-123", "name": "test.user", "roles": ["viewer"],
                        "auth": "oidc"}


def test_no_token_is_401_with_challenge(oidc_env):
    r = call("/view")
    assert r.status_code == 401
    assert r.headers["www-authenticate"] == 'Bearer realm="traceguard"'


def test_non_bearer_header_is_401(oidc_env):
    r = TestClient(make_app()).get("/view", headers={"Authorization": "Basic dXNlcjpwYXNz"})
    assert r.status_code == 401
    assert "invalid_token" in r.headers["www-authenticate"]


@pytest.mark.parametrize("claims", [
    {"exp": int(time.time()) - 600},          # expired (beyond the 60 s leeway)
    {"aud": "some-other-api"},                 # wrong audience
    {"iss": "https://evil.example/"},          # wrong issuer
    {"exp": None},                             # exp missing
    {"iat": None},                             # iat missing
    {"nbf": int(time.time()) + 3600},          # not valid yet
    {"sub": None},                             # no subject
])
def test_invalid_claims_are_401(oidc_env, make_token, claims):
    r = call("/view", make_token(**claims))
    assert r.status_code == 401
    assert r.headers["www-authenticate"] == 'Bearer realm="traceguard", error="invalid_token"'


def test_bad_signature_is_401(oidc_env, make_token, other_key):
    token = make_token(_key=other_key)  # same kid, different private key
    assert call("/view", token).status_code == 401


def test_alg_none_rejected(oidc_env):
    token = jwt.encode({"iss": TEST_ISSUER, "aud": TEST_AUDIENCE, "sub": "x", "roles": ["admin"],
                        "iat": int(time.time()), "exp": int(time.time()) + 300},
                       key=None, algorithm="none", headers={"kid": TEST_KID})
    assert call("/view", token).status_code == 401


def test_hs256_rejected(oidc_env, make_token):
    token = make_token(_key="a-shared-secret-long-enough-for-hmac-sha256!", _alg="HS256")
    assert call("/view", token).status_code == 401


def test_malformed_token_is_401(oidc_env):
    assert call("/view", "not.a.jwt").status_code == 401


def test_missing_role_is_403(oidc_env, make_token):
    r = call("/act", make_token(roles=["viewer"]), method="post")
    assert r.status_code == 403
    r = call("/view", make_token(roles=[]))
    assert r.status_code == 403


def test_role_hierarchy_over_http(oidc_env, make_token):
    assert call("/act", make_token(roles=["operator"]), method="post").status_code == 200
    assert call("/act", make_token(roles=["admin"]), method="post").json() == {"by": "user-123"}
    assert call("/view", make_token(roles=["admin"])).status_code == 200


def test_me_route(oidc_env, make_token):
    r = call("/me", make_token(roles=["operator", "unrelated"]))
    assert r.json() == {"subject": "user-123", "name": "test.user", "roles": ["operator"],
                        "auth": "oidc"}
    assert call("/me").status_code == 401


def test_tokens_are_never_logged(oidc_env, make_token, caplog):
    token = make_token(aud="wrong")
    with caplog.at_level(logging.DEBUG):
        r = call("/view", token)
    assert r.status_code == 401
    logged = " ".join(f"{rec.getMessage()} {vars(rec)}" for rec in caplog.records)
    assert token not in logged and token not in r.text
    assert "token audience mismatch" in logged  # the reason is logged, the token is not


def test_installed_authenticator_is_used(oidc_env, make_token, monkeypatch):
    app = make_app()
    auth.install_auth(app)  # built from env now; later env changes do not matter
    monkeypatch.setenv("TG_OIDC_AUDIENCE", "changed")
    auth.reset_default_authenticator()
    assert call("/view", make_token(), app=app).status_code == 200


# ---------- roles ----------

def test_principal_hierarchy():
    p = Principal("s", "n", frozenset({"operator"}), "oidc")
    assert p.has("viewer") and p.has("operator") and not p.has("admin")
    assert not Principal("s", "n", frozenset(), "oidc").has("viewer")
    assert Principal("s", "n", frozenset({"admin"}), "oidc").has("operator")


def test_extract_roles_dotted_path_and_formats():
    claims = {"realm_access": {"roles": ["operator", "offline_access"]},
              "scope_roles": "viewer admin", "csv": "viewer,operator",
              "https://example.com/roles": ["admin"]}
    assert extract_roles(claims, "realm_access.roles", {}) == {"operator"}
    assert extract_roles(claims, "scope_roles", {}) == {"viewer", "admin"}
    assert extract_roles(claims, "csv", {}) == {"viewer", "operator"}
    assert extract_roles(claims, "https://example.com/roles", {}) == {"admin"}
    assert extract_roles(claims, "missing.path", {}) == frozenset()


def test_role_map(oidc_env, monkeypatch, make_token):
    monkeypatch.setenv("TG_OIDC_ROLE_MAP", json.dumps({"sre-oncall": "operator",
                                                        "everyone": "viewer"}))
    monkeypatch.setenv("TG_OIDC_ROLES_CLAIM", "groups")
    token = make_token(roles=None, groups=["everyone", "sre-oncall", "admins"])
    r = call("/me", token)
    assert r.json()["roles"] == ["viewer", "operator"]


def test_dotted_claim_path_over_http(oidc_env, monkeypatch, make_token):
    monkeypatch.setenv("TG_OIDC_ROLES_CLAIM", "realm_access.roles")
    token = make_token(roles=None, realm_access={"roles": ["operator"]})
    assert call("/act", token, method="post").status_code == 200


def test_role_map_rejects_unknown_role():
    with pytest.raises(ConfigError, match="TG_OIDC_ROLE_MAP"):
        auth.parse_role_map('{"x": "superuser"}')
    with pytest.raises(ConfigError, match="TG_OIDC_ROLE_MAP"):
        auth.parse_role_map("[1, 2]")


# ---------- mode none ----------

def test_mode_none_in_dev(caplog):
    with caplog.at_level(logging.WARNING):
        a = Authenticator.from_env()
    assert "DISABLED" in caplog.text
    p = a.authenticate(None)
    assert p == Principal("dev-anonymous", "dev (auth disabled)", frozenset({"admin"}), "none")
    assert call("/act", method="post").json() == {"by": "dev-anonymous"}


def test_mode_none_dev_role(monkeypatch):
    monkeypatch.setenv("TG_DEV_ROLE", "viewer")
    assert call("/view").status_code == 200
    assert call("/act", method="post").status_code == 403


@pytest.mark.parametrize("env", ["staging", "prod"])
def test_mode_none_refused_outside_dev_test(monkeypatch, env):
    monkeypatch.setenv("TG_ENV", env)
    with pytest.raises(ConfigError, match="TG_AUTH_MODE=none"):
        Authenticator.from_env()


def test_mode_none_allowed_in_test_env(monkeypatch):
    monkeypatch.setenv("TG_ENV", "test")
    assert Authenticator.from_env().mode == "none"


# ---------- configuration ----------

def test_oidc_requires_issuer_and_audience(oidc_env, monkeypatch):
    monkeypatch.delenv("TG_OIDC_AUDIENCE")
    with pytest.raises(ConfigError, match="TG_OIDC_AUDIENCE"):
        Authenticator.from_env()
    monkeypatch.delenv("TG_OIDC_ISSUER")
    with pytest.raises(ConfigError, match="TG_OIDC_ISSUER"):
        Authenticator.from_env()


@pytest.mark.parametrize("algs", ["HS256", "none", "RS256,HS512"])
def test_symmetric_or_none_algorithms_refused(oidc_env, monkeypatch, algs):
    monkeypatch.setenv("TG_OIDC_ALGORITHMS", algs)
    with pytest.raises(ConfigError, match="TG_OIDC_ALGORITHMS"):
        Authenticator.from_env()


def test_static_jwks_file_bad_content(oidc_env, tmp_path, monkeypatch):
    bad = tmp_path / "bad.json"
    bad.write_text('{"keys": []}', encoding="utf-8")
    monkeypatch.setenv("TG_OIDC_JWKS_FILE", str(bad))
    with pytest.raises(ConfigError, match="TG_OIDC_JWKS_FILE"):
        Authenticator.from_env()


def test_prod_requires_https_jwks(oidc_env, monkeypatch):
    monkeypatch.setenv("TG_ENV", "prod")
    monkeypatch.delenv("TG_OIDC_JWKS_FILE")
    monkeypatch.setenv("TG_OIDC_JWKS_URL", "http://idp.internal/jwks")
    with pytest.raises(ConfigError, match="https"):
        OIDCConfig.from_env()


# ---------- JWKS fetching, rotation and failure ----------

class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class FakeIdP:
    def __init__(self, jwks, fail=False):
        self.jwks, self.fail, self.calls = jwks, fail, []

    def __call__(self, url):
        self.calls.append(url)
        if self.fail:
            raise httpx.ConnectError("idp down")
        if url.endswith("/.well-known/openid-configuration"):
            return {"issuer": TEST_ISSUER, "jwks_uri": "https://idp.test/certs"}
        return self.jwks


def url_authenticator(idp, clock):
    cfg = OIDCConfig(issuer=TEST_ISSUER, audience=TEST_AUDIENCE)
    cache = JWKSCache(cfg, fetch_json=idp, clock=clock, sleep=lambda s: None)
    return Authenticator("oidc", cfg, jwks=cache)


def test_discovery_and_cache(jwks, make_token):
    idp, clock = FakeIdP(jwks), FakeClock()
    a = url_authenticator(idp, clock)
    assert a.authenticate(f"Bearer {make_token()}").subject == "user-123"
    a.authenticate(f"Bearer {make_token()}")
    assert idp.calls == [TEST_ISSUER + "/.well-known/openid-configuration",
                         "https://idp.test/certs"]  # second token served from the cache
    clock.now += 601  # TTL expired: refetch (discovery result is kept)
    a.authenticate(f"Bearer {make_token()}")
    assert idp.calls[-1] == "https://idp.test/certs" and len(idp.calls) == 3


def test_unknown_kid_refetch_is_rate_limited(jwks, rsa_private_key, other_key, make_token):
    idp, clock = FakeIdP(jwks), FakeClock()
    a = url_authenticator(idp, clock)
    a.authenticate(f"Bearer {make_token()}")
    rotated = make_token(_key=other_key, _headers={"kid": "rotated"})
    clock.now += 5
    with pytest.raises(AuthError, match="unknown signing key"):
        a.authenticate(f"Bearer {rotated}")  # first load was 5 s ago: no refetch yet
    assert len(idp.calls) == 2
    clock.now += 30
    idp.jwks = {"keys": [public_jwk(rsa_private_key, TEST_KID),
                         public_jwk(other_key, "rotated")]}
    assert a.authenticate(f"Bearer {rotated}").subject == "user-123"  # refetched once
    assert len(idp.calls) == 3
    with pytest.raises(AuthError):
        a.authenticate(f"Bearer {make_token(_headers={'kid': 'nope'})}")
    assert len(idp.calls) == 3  # refetch attempted <30 s ago: not repeated


def test_idp_down_is_503(make_token):
    idp, clock = FakeIdP({}, fail=True), FakeClock()
    a = url_authenticator(idp, clock)
    with pytest.raises(AuthUnavailable):
        a.authenticate(f"Bearer {make_token()}")
    assert len(idp.calls) == 3  # retried with backoff
    app = make_app()
    auth.install_auth(app, a)
    r = call("/view", make_token(), app=app)
    assert r.status_code == 503 and "idp down" not in r.text


def test_circuit_breaker_opens(make_token):
    idp, clock = FakeIdP({}, fail=True), FakeClock()
    a = url_authenticator(idp, clock)
    for _ in range(3):
        with pytest.raises(AuthUnavailable):
            a.authenticate(f"Bearer {make_token()}")
    calls = len(idp.calls)
    with pytest.raises(AuthUnavailable):
        a.authenticate(f"Bearer {make_token()}")
    assert len(idp.calls) == calls and a.jwks.breaker.state == "open"  # failing fast


def test_stale_keys_kept_when_refresh_fails(jwks, make_token):
    idp, clock = FakeIdP(jwks), FakeClock()
    a = url_authenticator(idp, clock)
    a.authenticate(f"Bearer {make_token()}")
    idp.fail = True
    clock.now += 700
    assert a.authenticate(f"Bearer {make_token()}").subject == "user-123"


# ---------- CORS ----------

def preflight(app, origin="http://localhost:5173"):
    return TestClient(app).options("/view", headers={"Origin": origin,
                                                     "Access-Control-Request-Method": "GET"})


def test_cors_dev_wildcard_without_credentials():
    app = make_app()
    assert auth.build_cors(app, "*") == ["*"]
    r = preflight(app, "https://anything.example")
    assert r.headers["access-control-allow-origin"] == "*"
    assert "access-control-allow-credentials" not in r.headers


def test_cors_explicit_origins_allow_credentials(monkeypatch):
    monkeypatch.setenv("TG_CORS_ORIGINS", " http://localhost:5173 , https://tg.example ")
    app = make_app()
    assert auth.build_cors(app, "*") == ["http://localhost:5173", "https://tg.example"]
    r = preflight(app)
    assert r.headers["access-control-allow-origin"] == "http://localhost:5173"
    assert r.headers["access-control-allow-credentials"] == "true"
    assert "x-request-id" in r.headers["access-control-allow-headers"].lower()
    assert "access-control-allow-origin" not in preflight(app, "https://evil.example").headers


def test_cors_wildcard_refused_with_oidc(oidc_env, monkeypatch):
    monkeypatch.delenv("TG_CORS_ORIGINS")
    with pytest.raises(ConfigError, match="TG_CORS_ORIGINS"):
        auth.build_cors(make_app(), "*")


def test_cors_no_default_in_prod(monkeypatch):
    monkeypatch.setenv("TG_ENV", "prod")
    monkeypatch.setenv("TG_AUTH_MODE", "oidc")
    assert auth.build_cors(make_app(), "http://localhost:5173") == []


def test_require_role_rejects_unknown_role():
    with pytest.raises(ValueError):
        require_role("superuser")
