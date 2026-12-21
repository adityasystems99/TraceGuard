"""Local-dev OIDC helper: makes a throwaway RSA key + static JWKS, and mints test JWTs.

DEVELOPMENT ONLY. The private key lives in .local/ (ignored by Git). The chart verifies tokens
against the JWKS Secret, so the same code path as production (signature, exp, iss, aud, roles)
runs, just with a key we own instead of an identity provider's.

  python scripts/local_oidc.py gen                 # creates .local/oidc-private.pem + jwks.json
  python scripts/local_oidc.py mint [--role admin] [--ttl 3600] [--aud ...] [--iss ...]
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

LOCAL = Path(__file__).resolve().parent.parent / ".local"
KEY, JWKS = LOCAL / "oidc-private.pem", LOCAL / "jwks.json"
KID = "traceguard-local-1"
# These two must equal auth.oidc.issuer / audience in values-local.yaml.
ISSUER = "https://oidc.local.invalid/traceguard"
AUDIENCE = "traceguard-local"


def gen() -> None:
    LOCAL.mkdir(exist_ok=True)
    if KEY.exists() and JWKS.exists():
        print("keys already exist (kept)")
        return
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    KEY.write_bytes(key.private_bytes(serialization.Encoding.PEM,
                                      serialization.PrivateFormat.PKCS8,
                                      serialization.NoEncryption()))
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    jwk.update(kid=KID, use="sig", alg="RS256")
    JWKS.write_text(json.dumps({"keys": [jwk]}), encoding="utf-8")
    print("created", KEY, "and", JWKS)


def mint(role: str, ttl: int, aud: str, iss: str) -> str:
    now = int(time.time())
    claims = {"iss": iss, "aud": aud, "sub": f"local-{role}", "preferred_username": f"local-{role}",
              "roles": [role], "iat": now, "nbf": now, "exp": now + ttl}
    return jwt.encode(claims, KEY.read_text(), algorithm="RS256", headers={"kid": KID})


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("gen")
    m = sub.add_parser("mint")
    m.add_argument("--role", default="admin", choices=["viewer", "operator", "admin"])
    m.add_argument("--ttl", type=int, default=3600)
    m.add_argument("--aud", default=AUDIENCE)
    m.add_argument("--iss", default=ISSUER)
    a = p.parse_args()
    if a.cmd == "gen":
        gen()
    else:
        sys.stdout.write(mint(a.role, a.ttl, a.aud, a.iss) + "\n")
