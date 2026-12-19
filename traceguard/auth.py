"""Authentication (who is calling) and authorization (what they may do) for our HTTP services.

Production: an OpenID Connect (OIDC) identity provider signs JSON Web Tokens (JWTs). The auth
proxy in front of the services passes the token as `Authorization: Bearer <jwt>`. We verify the
signature with the provider's public keys (its JWKS), then check expiry, issuer and audience,
and read the caller's roles from a claim.

Roles are hierarchical: viewer < operator < admin, so an operator may do everything a viewer
may. Endpoints declare the role they need with the FastAPI dependency `require_role("viewer")`.
A missing or invalid token gives 401 (with `WWW-Authenticate: Bearer`); a valid token without
the role gives 403. Tokens are never logged or echoed.

Dev/test only: TG_AUTH_MODE=none skips all of this and treats every caller as a local
"dev-anonymous" user with TG_DEV_ROLE (default admin), and logs a WARNING at startup.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Any

import httpx
import jwt
from fastapi import Depends, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware

from traceguard.resilience import CircuitBreaker, retry
from traceguard.settings import (
    ConfigError,
    auth_mode,
    env_float,
    env_list,
    env_str,
    is_production_like,
    tg_env,
)

log = logging.getLogger("traceguard.auth")

ROLES = ("viewer", "operator", "admin")
_RANK = {role: i for i, role in enumerate(ROLES)}
DEFAULT_ALGORITHMS = ("RS256", "ES256")
_ASYMMETRIC = {"RS256", "RS384", "RS512", "PS256", "PS384", "PS512",
               "ES256", "ES256K", "ES384", "ES512", "EdDSA"}
MAX_TOKEN_CHARS = 16_384
JWKS_TTL_S = 600.0
JWKS_MIN_REFETCH_S = 30.0
HTTP_TIMEOUT_S = 5.0


class AuthError(Exception):
    """The request is not authenticated (401). `reason` is a fixed text, never token content."""

    def __init__(self, reason: str, token_present: bool = True):
        super().__init__(reason)
        self.reason, self.token_present = reason, token_present


class AuthUnavailable(Exception):
    """The identity provider's keys cannot be fetched right now (503)."""


@dataclass(frozen=True)
class Principal:
    subject: str
    name: str
    roles: frozenset[str]
    auth: str  # "oidc" or "none"

    def has(self, role: str) -> bool:
        """True when any of the principal's roles is `role` or higher in the hierarchy."""
        needed = _RANK[role]
        return any(_RANK.get(r, -1) >= needed for r in self.roles)

    def to_dict(self) -> dict:
        return {"subject": self.subject, "name": self.name,
                "roles": sorted(self.roles, key=lambda r: _RANK.get(r, -1)), "auth": self.auth}


# ---------- configuration ----------

@dataclass(frozen=True)
class OIDCConfig:
    issuer: str
    audience: str
    jwks_url: str | None = None
    jwks_file: str | None = None
    algorithms: tuple[str, ...] = DEFAULT_ALGORITHMS
    roles_claim: str = "roles"
    role_map: dict[str, str] = field(default_factory=dict)
    leeway_s: float = 60.0
    subject_claim: str = "sub"
    name_claim: str = "preferred_username"

    @classmethod
    def from_env(cls) -> OIDCConfig:
        issuer = env_str("TG_OIDC_ISSUER")
        audience = env_str("TG_OIDC_AUDIENCE")
        if not issuer:
            raise ConfigError("TG_OIDC_ISSUER is required when TG_AUTH_MODE=oidc")
        if not audience:
            raise ConfigError("TG_OIDC_AUDIENCE is required when TG_AUTH_MODE=oidc")
        algorithms = tuple(env_list("TG_OIDC_ALGORITHMS", ",".join(DEFAULT_ALGORITHMS)))
        bad = [a for a in algorithms if a not in _ASYMMETRIC]
        if bad or not algorithms:
            raise ConfigError("TG_OIDC_ALGORITHMS may only list asymmetric algorithms such as "
                              f"RS256 or ES256 (not none/HS*), got {bad or 'nothing'}")
        jwks_url = env_str("TG_OIDC_JWKS_URL")
        jwks_file = env_str("TG_OIDC_JWKS_FILE")
        if is_production_like() and not jwks_file:
            for name, url in (("TG_OIDC_JWKS_URL", jwks_url), ("TG_OIDC_ISSUER", issuer)):
                if url and not url.startswith("https://"):
                    raise ConfigError(f"{name} must use https:// when TG_ENV={tg_env()}")
        return cls(issuer=issuer, audience=audience, jwks_url=jwks_url, jwks_file=jwks_file,
                   algorithms=algorithms,
                   roles_claim=env_str("TG_OIDC_ROLES_CLAIM", "roles"),
                   role_map=parse_role_map(env_str("TG_OIDC_ROLE_MAP")),
                   leeway_s=env_float("TG_OIDC_LEEWAY_S", 60.0),
                   subject_claim=env_str("TG_OIDC_SUBJECT_CLAIM", "sub"),
                   name_claim=env_str("TG_OIDC_NAME_CLAIM", "preferred_username"))


def parse_role_map(raw: str | None) -> dict[str, str]:
    """TG_OIDC_ROLE_MAP: a JSON object {"idp-group": "viewer|operator|admin", ...}."""
    if not raw:
        return {}
    try:
        mapping = json.loads(raw)
    except json.JSONDecodeError:
        raise ConfigError("TG_OIDC_ROLE_MAP must be a JSON object") from None
    if not isinstance(mapping, dict):
        raise ConfigError("TG_OIDC_ROLE_MAP must be a JSON object")
    for name, role in mapping.items():
        if role not in ROLES:
            raise ConfigError(f"TG_OIDC_ROLE_MAP maps {name!r} to {role!r}; "
                              f"allowed roles: {', '.join(ROLES)}")
    return {str(k): v for k, v in mapping.items()}


def extract_roles(claims: dict, claim_path: str, role_map: dict[str, str]) -> frozenset[str]:
    """TraceGuard roles found in the token.

    The claim is looked up by its full name first (namespaced claims such as
    "https://example.com/roles" contain dots), then as a dotted path ("realm_access.roles").
    Its value may be a list or a space/comma separated string. Each name goes through the role
    map; names that already are TraceGuard roles map to themselves; others are ignored.
    """
    if claim_path in claims:
        value: Any = claims[claim_path]
    else:
        value = claims
        for part in claim_path.split("."):
            value = value.get(part) if isinstance(value, dict) else None
    if isinstance(value, str):
        names = re.split(r"[\s,]+", value)
    elif isinstance(value, list | tuple):
        names = [str(v) for v in value]
    else:
        names = []
    roles = set()
    for name in (n.strip() for n in names):
        role = role_map.get(name) or (name if name in _RANK else None)
        if role:
            roles.add(role)
    return frozenset(roles)


# ---------- signing keys ----------

def _http_get_json(url: str) -> dict:
    response = httpx.get(url, timeout=HTTP_TIMEOUT_S, follow_redirects=False)
    response.raise_for_status()
    data = response.json()
    if not isinstance(data, dict):
        raise ValueError("expected a JSON object")
    return data


class JWKSCache:
    """The identity provider's public signing keys, by key id (kid).

    Keys come from a static JWKS file (TG_OIDC_JWKS_FILE), the JWKS URL, or the URL found by
    OIDC discovery. They are cached for `ttl_s`; a token signed with an unknown kid (the provider
    rotated its keys) triggers a refetch, at most once every `min_refetch_s`. HTTP fetches use a
    5 s timeout, retries with backoff and jitter, and a circuit breaker.
    """

    def __init__(self, cfg: OIDCConfig, fetch_json: Callable[[str], dict] = _http_get_json,
                 clock: Callable[[], float] = time.monotonic, ttl_s: float = JWKS_TTL_S,
                 min_refetch_s: float = JWKS_MIN_REFETCH_S,
                 sleep: Callable[[float], None] = time.sleep):
        self.cfg, self.fetch_json, self.clock, self.sleep = cfg, fetch_json, clock, sleep
        self.ttl_s, self.min_refetch_s = ttl_s, min_refetch_s
        self.breaker = CircuitBreaker("oidc-jwks", max_failures=3, reset_s=30.0, clock=clock)
        self._keys: dict[str | None, tuple[jwt.PyJWK, str | None]] | None = None
        self._fetched_at = 0.0
        self._last_attempt: float | None = None
        self._jwks_uri = cfg.jwks_url
        self._lock = threading.Lock()
        if cfg.jwks_file:  # fail at startup, not on the first request, if the file is bad
            try:
                self._store(self._load())
            except Exception as e:
                raise ConfigError(f"TG_OIDC_JWKS_FILE cannot be used as a JWKS: "
                                  f"{type(e).__name__}") from None

    def _load(self) -> dict:
        if self.cfg.jwks_file:
            return json.loads(Path(self.cfg.jwks_file).read_text(encoding="utf-8"))

        def fetch() -> dict:
            def once() -> dict:
                if self._jwks_uri is None:
                    discovery = self.cfg.issuer.rstrip("/") + "/.well-known/openid-configuration"
                    uri = self.fetch_json(discovery).get("jwks_uri")
                    if not isinstance(uri, str) or not uri:
                        raise ValueError("OIDC discovery document has no jwks_uri")
                    self._jwks_uri = uri
                return self.fetch_json(self._jwks_uri)
            return retry(once, attempts=3, base_s=0.2, max_s=2.0,
                         retry_on=(httpx.HTTPError, ValueError), sleep=self.sleep)

        return self.breaker.call(fetch)

    def _store(self, jwks: dict) -> None:
        keys: dict[str | None, tuple[jwt.PyJWK, str | None]] = {}
        for data in jwks.get("keys", []):
            if not isinstance(data, dict) or data.get("use", "sig") != "sig":
                continue
            if data.get("kty") == "oct":  # shared-secret keys are never accepted
                continue
            try:
                keys[data.get("kid")] = (jwt.PyJWK(data), data.get("alg"))
            except jwt.PyJWTError as e:
                log.warning("skipping unusable JWKS key", extra={"kid": data.get("kid"),
                                                               "error": type(e).__name__})
        if not keys:
            raise ValueError("JWKS contains no usable signing keys")
        self._keys, self._fetched_at = keys, self.clock()

    def _refresh(self) -> None:
        self._last_attempt = self.clock()
        try:
            self._store(self._load())
        except Exception as e:
            log.warning("could not refresh OIDC signing keys",
                        extra={"error": type(e).__name__, "breaker": self.breaker.state})
            if self._keys is None:
                raise AuthUnavailable("signing keys unavailable") from None

    def _may_refetch(self) -> bool:
        last = self._last_attempt
        return last is None or self.clock() - last >= self.min_refetch_s

    def get_key(self, kid: str | None) -> tuple[jwt.PyJWK, str | None]:
        """(key, the alg the JWKS declares for it or None) for a kid; AuthError if unknown."""
        with self._lock:
            if self._keys is None:
                self._refresh()  # first use: the breaker limits repeated failures
            elif self.clock() - self._fetched_at >= self.ttl_s and self._may_refetch():
                self._refresh()  # expired: keep using the old keys if the refresh fails
            keys = self._keys or {}
            if kid is None and len(keys) == 1:
                return next(iter(keys.values()))
            if kid not in keys and self._may_refetch():
                self._refresh()  # unknown kid: the provider may have rotated its keys
                keys = self._keys or {}
            if kid in keys:
                return keys[kid]
        raise AuthError("unknown signing key")


# ---------- authenticator ----------

class Authenticator:
    """Turns an Authorization header into a Principal (or raises AuthError/AuthUnavailable)."""

    def __init__(self, mode: str, oidc: OIDCConfig | None = None, dev_role: str = "admin",
                 jwks: JWKSCache | None = None):
        if mode not in ("none", "oidc"):
            raise ConfigError(f"TG_AUTH_MODE must be none or oidc, got {mode!r}")
        if mode == "oidc" and oidc is None:
            raise ConfigError("oidc mode needs an OIDC configuration")
        if dev_role not in ROLES:
            raise ConfigError(f"TG_DEV_ROLE must be one of {', '.join(ROLES)}, got {dev_role!r}")
        self.mode, self.oidc, self.dev_role = mode, oidc, dev_role
        self.jwks = jwks if jwks is not None or oidc is None else JWKSCache(oidc)
        if mode == "none":
            log.warning("authentication is DISABLED (TG_AUTH_MODE=none): every caller is "
                        "treated as %s; allowed only in dev/test", dev_role,
                        extra={"event": "auth_disabled", "dev_role": dev_role})

    @classmethod
    def from_env(cls) -> Authenticator:
        mode = auth_mode()
        if mode == "none":
            if is_production_like():
                raise ConfigError(f"TG_AUTH_MODE=none is only allowed when TG_ENV is dev or "
                                  f"test (TG_ENV={tg_env()})")
            return cls("none", dev_role=(env_str("TG_DEV_ROLE", "admin") or "admin").lower())
        return cls("oidc", OIDCConfig.from_env())

    def authenticate(self, authorization: str | None) -> Principal:
        if self.mode == "none":
            return Principal("dev-anonymous", "dev (auth disabled)", frozenset({self.dev_role}),
                             "none")
        token = bearer_token(authorization)
        claims = self.verify(token)
        cfg = self.oidc
        subject = claims.get(cfg.subject_claim)
        if not isinstance(subject, str) or not subject:
            raise AuthError(f"token has no {cfg.subject_claim} claim")
        name = claims.get(cfg.name_claim)
        return Principal(subject=subject, name=name if isinstance(name, str) and name else subject,
                         roles=extract_roles(claims, cfg.roles_claim, cfg.role_map), auth="oidc")

    def verify(self, token: str) -> dict:
        """Verified claims of a JWT; AuthError with a fixed reason otherwise."""
        cfg = self.oidc
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError:
            raise AuthError("malformed token") from None
        alg = header.get("alg")
        if alg not in cfg.algorithms:
            raise AuthError("token algorithm not allowed")
        key, declared_alg = self.jwks.get_key(header.get("kid"))
        if declared_alg and declared_alg != alg:
            raise AuthError("token algorithm does not match its key")
        try:
            return jwt.decode(token, key=key.key, algorithms=[alg], audience=cfg.audience,
                              issuer=cfg.issuer, leeway=cfg.leeway_s,
                              options={"require": ["exp", "iat", "iss", "aud"]})
        except jwt.ExpiredSignatureError:
            raise AuthError("token expired") from None
        except jwt.InvalidAudienceError:
            raise AuthError("token audience mismatch") from None
        except jwt.InvalidIssuerError:
            raise AuthError("token issuer mismatch") from None
        except jwt.InvalidSignatureError:
            raise AuthError("token signature invalid") from None
        except jwt.MissingRequiredClaimError:
            raise AuthError("token misses a required claim") from None
        except jwt.ImmatureSignatureError:
            raise AuthError("token not yet valid") from None
        except jwt.PyJWTError:
            raise AuthError("token invalid") from None


def bearer_token(authorization: str | None) -> str:
    if not authorization or not authorization.strip():
        raise AuthError("no bearer token", token_present=False)
    scheme, _, token = authorization.strip().partition(" ")
    token = token.strip()
    if scheme.lower() != "bearer" or not token:
        raise AuthError("authorization header is not a bearer token")
    if len(token) > MAX_TOKEN_CHARS:
        raise AuthError("token too large")
    return token


_default: Authenticator | None = None
_default_lock = threading.Lock()


def default_authenticator() -> Authenticator:
    """The process-wide Authenticator built from env vars on first use."""
    global _default
    with _default_lock:
        if _default is None:
            _default = Authenticator.from_env()
        return _default


def reset_default_authenticator() -> None:
    """Forget the cached Authenticator (tests change env vars between cases)."""
    global _default
    with _default_lock:
        _default = None


def install_auth(app, authenticator: Authenticator | None = None) -> Authenticator:
    """Attach an Authenticator to the app (call at startup so config errors surface early)."""
    app.state.tg_auth = authenticator or Authenticator.from_env()
    return app.state.tg_auth


def _authenticator_for(request: Request) -> Authenticator:
    return getattr(request.app.state, "tg_auth", None) or default_authenticator()


def _challenge(error: AuthError) -> dict[str, str]:
    if error.token_present:
        return {"WWW-Authenticate": 'Bearer realm="traceguard", error="invalid_token"'}
    return {"WWW-Authenticate": 'Bearer realm="traceguard"'}


def require_role(role: str):
    """FastAPI dependency: the caller's Principal, if it has `role` (or a higher one).

    Use as `principal: Principal = Depends(require_role("operator"))`.
    """
    if role not in _RANK:
        raise ValueError(f"unknown role {role!r}; roles: {', '.join(ROLES)}")

    def dependency(request: Request) -> Principal:
        try:
            principal = _authenticator_for(request).authenticate(
                request.headers.get("authorization"))
        except AuthError as e:
            level = logging.WARNING if e.token_present else logging.DEBUG
            log.log(level, "authentication failed", extra={"reason": e.reason})
            raise HTTPException(401, detail="authentication required",
                                headers=_challenge(e)) from None
        except AuthUnavailable:
            log.error("authentication unavailable: identity provider keys cannot be fetched")
            raise HTTPException(503, detail="authentication temporarily unavailable") from None
        if not principal.has(role):
            log.warning("permission denied", extra={"subject": principal.subject,
                                                    "required_role": role})
            raise HTTPException(403, detail=f"requires role {role}")
        request.state.principal = principal
        return principal

    dependency.__name__ = f"require_{role}"
    return dependency


# Ready-made parameter types (avoid calls in defaults, ruff B008): `def f(p: OperatorPrincipal)`
ViewerPrincipal = Annotated[Principal, Depends(require_role("viewer"))]
OperatorPrincipal = Annotated[Principal, Depends(require_role("operator"))]
AdminPrincipal = Annotated[Principal, Depends(require_role("admin"))]


def add_me_route(target, path: str = "/me") -> None:
    """Add `GET /me` (viewer) returning {subject, name, roles, auth} to an app or APIRouter."""
    def me(principal: ViewerPrincipal) -> dict:
        return principal.to_dict()

    target.add_api_route(path, me, methods=["GET"], summary="The authenticated caller")


def build_cors(app, default_dev_origins: str | list[str]) -> list[str]:
    """Add CORS middleware with origins from TG_CORS_ORIGINS (or the dev default).

    In staging/prod there is no default: origins must be listed explicitly. "*" is only allowed
    while auth is off (TG_AUTH_MODE=none), and credentials are only allowed with explicit origins.
    Returns the origins in use (empty list = no CORS middleware added).
    """
    origins = env_list("TG_CORS_ORIGINS")
    if not origins and not is_production_like():
        default = (default_dev_origins if isinstance(default_dev_origins, str)
                   else ",".join(default_dev_origins))
        origins = [o.strip() for o in default.split(",") if o.strip()]
    if "*" in origins and (auth_mode() != "none" or is_production_like()):
        raise ConfigError("TG_CORS_ORIGINS='*' is only allowed with TG_AUTH_MODE=none in dev/test;"
                          " list the allowed origins instead")
    if not origins:
        return []
    wildcard = "*" in origins
    app.add_middleware(CORSMiddleware, allow_origins=["*"] if wildcard else origins,
                       allow_credentials=not wildcard,
                       allow_methods=["GET", "POST", "OPTIONS"],
                       allow_headers=["Authorization", "Content-Type", "X-Request-ID"],
                       expose_headers=["X-Request-ID"])
    return origins
