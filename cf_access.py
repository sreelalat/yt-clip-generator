"""Cloudflare Access identity resolution for self-hosted multi-user sharing.

When OpenShorts is placed behind Cloudflare Tunnel + Cloudflare Access,
Cloudflare authenticates each friend at the edge and attaches a signed JWT
(``Cf-Access-Jwt-Assertion`` header / ``CF_Authorization`` cookie) plus
``Cf-Access-Authenticated-User-Email``.

Configuration (all optional; off by default so single-user self-hosting works
unchanged):
  - ``CF_ACCESS_TEAM_DOMAIN``: Cloudflare Zero Trust team domain
    (e.g. ``myteam`` or ``myteam.cloudflareaccess.com``).
  - ``CF_ACCESS_AUD``: Application Audience (AUD) tag from Cloudflare Access.
  - ``CF_ACCESS_TRUST_HEADER``: ``1``/``true`` to trust
    ``Cf-Access-Authenticated-User-Email`` without JWT verification (only safe
    when the app is bound to localhost / reachable exclusively via ``cloudflared``;
    ignored whenever ``CF_ACCESS_TEAM_DOMAIN`` and ``CF_ACCESS_AUD`` are set).
  - ``CF_ACCESS_REQUIRED``: ``1``/``true`` to reject unauthenticated ``/api/*``
    requests (except ``/api/config`` and ``/health``) with 401 when CF Access
    is enabled.
"""
from __future__ import annotations

import hashlib
import os
import re
import threading
from dataclasses import dataclass
from typing import Optional

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_TRUE_VALUES = ("1", "true", "yes", "on")

_JWK_LOCK = threading.Lock()
_JWK_CLIENTS: dict[str, object] = {}


@dataclass(frozen=True)
class CfAccessUser:
    """Verified Cloudflare Access user identity."""

    email: str
    owner_key: str


def _env_bool(name: str) -> bool:
    return (os.environ.get(name) or "").strip().lower() in _TRUE_VALUES


def _team_host() -> str:
    raw = (os.environ.get("CF_ACCESS_TEAM_DOMAIN") or "").strip()
    if not raw:
        return ""
    if raw.startswith(("http://", "https://")):
        raw = raw.split("://", 1)[1]
    raw = raw.split("/", 1)[0].strip().lower()
    if raw and "." not in raw:
        raw = f"{raw}.cloudflareaccess.com"
    return raw


def _aud_tag() -> str:
    return (os.environ.get("CF_ACCESS_AUD") or "").strip()


def jwt_mode_enabled() -> bool:
    """True when cryptographic CF Access JWT verification is configured."""
    return bool(_team_host() and _aud_tag())


def trust_header_enabled() -> bool:
    """True when header-only mode is enabled (only without JWT config)."""
    return not jwt_mode_enabled() and _env_bool("CF_ACCESS_TRUST_HEADER")


def enabled() -> bool:
    """True when Cloudflare Access user isolation is active."""
    return jwt_mode_enabled() or trust_header_enabled()


def required() -> bool:
    """True when unauthenticated requests must be rejected with 401."""
    return enabled() and _env_bool("CF_ACCESS_REQUIRED")


def make_owner_key(email: str) -> str:
    """Return a deterministic, filesystem-safe opaque owner id for an email."""
    digest = hashlib.sha256(email.strip().lower().encode("utf-8")).hexdigest()[:16]
    return f"cf_{digest}"


def _jwk_client(team_host: str):
    import jwt

    certs_url = f"https://{team_host}/cdn-cgi/access/certs"
    with _JWK_LOCK:
        client = _JWK_CLIENTS.get(certs_url)
        if client is None:
            client = jwt.PyJWKClient(certs_url, cache_keys=True, lifespan=3600)
            _JWK_CLIENTS[certs_url] = client
        return client


def verify_jwt_token(token: str) -> Optional[str]:
    """Verify a Cloudflare Access JWT and return the normalized email, or None."""
    team_host = _team_host()
    aud = _aud_tag()
    if not team_host or not aud or not token:
        return None
    try:
        import jwt

        client = _jwk_client(team_host)
        signing_key = client.get_signing_key_from_jwt(token)
        payload = jwt.decode(
            token,
            signing_key.key,
            algorithms=["RS256"],
            audience=aud,
            issuer=f"https://{team_host}",
        )
    except Exception:
        return None

    raw_email = str(payload.get("email") or payload.get("sub") or "").strip().lower()
    if not raw_email or not _EMAIL_RE.match(raw_email):
        return None
    return raw_email


def resolve_user(request) -> Optional[CfAccessUser]:
    """Resolve the authenticated Cloudflare Access user from ``request``, if any."""
    if request is None:
        return None

    if jwt_mode_enabled():
        token = (request.headers.get("cf-access-jwt-assertion") or "").strip()
        if not token:
            try:
                token = (request.cookies.get("CF_Authorization") or "").strip()
            except Exception:
                token = ""
        email = verify_jwt_token(token)
        if not email:
            return None
        return CfAccessUser(email=email, owner_key=make_owner_key(email))

    if trust_header_enabled():
        email = (request.headers.get("cf-access-authenticated-user-email") or "").strip().lower()
        if not email or not _EMAIL_RE.match(email):
            return None
        return CfAccessUser(email=email, owner_key=make_owner_key(email))

    return None


def owner_key(request) -> Optional[str]:
    """Return the caller's ``cf_<hash>`` owner key, or None."""
    user = resolve_user(request)
    return user.owner_key if user else None
