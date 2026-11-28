"""Acting on behalf of a person (einfachllm Stage B, docs/delegation.md).

The flow, for an agent that serves people through an app:

1. The person signs in to the app; the app calls the agent with the person's
   access token (`Authorization: Bearer`, audience = the agent).
2. The agent exchanges it at the IdP for a token whose audience is the gateway
   (Keycloak standard token exchange, or Entra ID On-Behalf-Of). The IdP
   checks the person's token and writes the agent's client id into the new
   one (`azp`). That exchange is the agent's check of the incoming token: a
   forged, expired or foreign token is refused by the IdP, and the request
   with it (401). The agent never trusts a user id it is told.
3. Every model and tool call then carries the agent's own credential in
   `Authorization` and the exchanged token in `EinfachLLM-On-Behalf-Of`. The
   gateway verifies it, checks it was issued to this agent, resolves the
   person and narrows the call to what the agent and the person may do.

The person's token never leaves the agent except to the IdP; the exchanged
one only goes to the gateway. Neither is written into the conversation.

Environment:
  AGENT_DELEGATION                 off (default) | optional | required
  DELEGATION_FLOW                  keycloak | entra
  DELEGATION_TOKEN_URL             the IdP's token endpoint
  DELEGATION_CLIENT_ID             the agent's client id at the IdP
  DELEGATION_CLIENT_SECRET[_FILE]  its client secret (a file for a mounted Secret)
  DELEGATION_AUDIENCE              keycloak: the gateway's client id
  DELEGATION_SCOPE                 keycloak: a client scope that makes the gateway an
                                   available audience (optional); entra: the gateway's
                                   scope, e.g. api://<gateway app id>/access_as_user
  DELEGATION_HEADER                header toward the gateway (default EinfachLLM-On-Behalf-Of)

`optional` serves calls without a person token with the agent's own rights
(Stage A); `required` refuses them, so no call runs without a person behind it.
"""

from __future__ import annotations

import asyncio
import base64
import contextvars
import hashlib
import json
import logging
import os
import time
from contextlib import contextmanager
from dataclasses import dataclass, field

import httpx

MODES = ("off", "optional", "required")
_EXCHANGE_MARGIN = 60  # seconds before `exp` at which a cached token is renewed

# The person's token for the request being served. Set by the A2A middleware
# (or the terminal runner) and inherited by every task the request starts.
_subject: contextvars.ContextVar[str | None] = contextvars.ContextVar("einfachllm_delegation_subject", default=None)


class DelegationError(Exception):
    """The person's token could not be exchanged; the request must be refused."""


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default)


def _secret() -> str:
    path = _env("DELEGATION_CLIENT_SECRET_FILE")
    if path:
        with open(path, encoding="utf-8") as f:
            return f.read().strip()
    return _env("DELEGATION_CLIENT_SECRET")


def _exp(token: str) -> float:
    """`exp` of a JWT, read without verification: only to schedule renewal."""
    try:
        payload = token.split(".")[1]
        return float(json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))["exp"])
    except (IndexError, KeyError, ValueError):
        return time.time() + 60


@dataclass
class DelegationSettings:
    mode: str = field(default_factory=lambda: _env("AGENT_DELEGATION", "off"))
    flow: str = field(default_factory=lambda: _env("DELEGATION_FLOW", "keycloak"))
    token_url: str = field(default_factory=lambda: _env("DELEGATION_TOKEN_URL"))
    client_id: str = field(default_factory=lambda: _env("DELEGATION_CLIENT_ID"))
    client_secret: str = field(default_factory=_secret, repr=False)
    audience: str = field(default_factory=lambda: _env("DELEGATION_AUDIENCE"))
    scope: str = field(default_factory=lambda: _env("DELEGATION_SCOPE"))
    header: str = field(default_factory=lambda: _env("DELEGATION_HEADER", "EinfachLLM-On-Behalf-Of"))

    def __post_init__(self):
        if self.mode not in MODES:
            raise ValueError(f"AGENT_DELEGATION must be one of {MODES}, not {self.mode!r}")
        if self.mode != "off":
            if self.flow not in ("keycloak", "entra"):
                raise ValueError("DELEGATION_FLOW must be keycloak or entra")
            missing = [n for n, v in (("DELEGATION_TOKEN_URL", self.token_url),
                                      ("DELEGATION_CLIENT_ID", self.client_id),
                                      ("DELEGATION_CLIENT_SECRET", self.client_secret)) if not v]
            if self.flow == "keycloak" and not self.audience:
                missing.append("DELEGATION_AUDIENCE")
            if self.flow == "entra" and not self.scope:
                missing.append("DELEGATION_SCOPE")
            if missing:
                raise ValueError("delegation is on but these are not set: " + ", ".join(missing))

    def exchange_form(self, subject_token: str) -> dict[str, str]:
        if self.flow == "entra":
            return {
                "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                "requested_token_use": "on_behalf_of",
                "assertion": subject_token,
                "scope": self.scope,
                "client_id": self.client_id,
                "client_secret": self.client_secret,
            }
        form = {
            "grant_type": "urn:ietf:params:oauth:grant-type:token-exchange",
            "subject_token": subject_token,
            "subject_token_type": "urn:ietf:params:oauth:token-type:access_token",
            "requested_token_type": "urn:ietf:params:oauth:token-type:access_token",
            "audience": self.audience,
            "client_id": self.client_id,
            "client_secret": self.client_secret,
        }
        if self.scope:
            form["scope"] = self.scope
        return form


class Delegation:
    """Exchanges person tokens and caches the results until shortly before expiry."""

    def __init__(self, settings: DelegationSettings | None = None, client: httpx.AsyncClient | None = None):
        self.settings = settings or DelegationSettings()
        self._client = client
        self._cache: dict[str, tuple[str, float]] = {}
        self._lock = asyncio.Lock()

    @property
    def enabled(self) -> bool:
        return self.settings.mode != "off"

    @property
    def required(self) -> bool:
        return self.settings.mode == "required"

    async def exchange(self, subject_token: str) -> str:
        """The gateway token for this person token; raises DelegationError."""
        key = hashlib.sha256(subject_token.encode()).hexdigest()
        cached = self._cache.get(key)
        if cached and cached[1] - _EXCHANGE_MARGIN > time.time():
            return cached[0]
        async with self._lock:
            cached = self._cache.get(key)
            if cached and cached[1] - _EXCHANGE_MARGIN > time.time():
                return cached[0]
            client = self._client or httpx.AsyncClient(timeout=10.0)
            try:
                resp = await client.post(self.settings.token_url, data=self.settings.exchange_form(subject_token))
            except httpx.HTTPError as e:
                raise DelegationError(f"identity provider unreachable: {type(e).__name__}") from e
            finally:
                if self._client is None:
                    await client.aclose()
            if resp.status_code != 200:
                # The IdP's reason (invalid, expired, not for this client) is
                # logged by the caller without the token itself.
                try:
                    reason = resp.json().get("error_description") or resp.json().get("error")
                except ValueError:
                    reason = f"HTTP {resp.status_code}"
                raise DelegationError(f"token exchange refused: {reason}")
            token = resp.json().get("access_token")
            if not token:
                raise DelegationError("token exchange returned no access_token")
            # Drop expired entries so the cache stays as small as the set of
            # people currently talking to the agent.
            now = time.time()
            self._cache = {k: v for k, v in self._cache.items() if v[1] > now}
            self._cache[key] = (token, _exp(token))
            return token

    async def header(self) -> dict[str, str]:
        """The on-behalf-of header for the current request, if it has a person."""
        if not self.enabled:
            return {}
        subject = _subject.get()
        if subject is None:
            if self.required:
                # Fail closed: a call path that lost the person must not run
                # with the agent's own rights.
                raise DelegationError("this agent acts only on behalf of a person, and the request has none")
            return {}
        return {self.settings.header: await self.exchange(subject)}


_default: Delegation | None = None


def default_delegation() -> Delegation:
    """The process-wide instance configured from the environment, shared by
    the A2A middleware and the agent so a token is exchanged once."""
    global _default
    if _default is None:
        _default = Delegation()
    return _default


@contextmanager
def on_behalf_of(subject_token: str | None):
    """Serve everything inside this block for the person whose token this is."""
    reset = _subject.set(subject_token)
    try:
        yield
    finally:
        _subject.reset(reset)


def current_subject() -> str | None:
    return _subject.get()


log = logging.getLogger("einfachllm_agent.delegation")

PUBLIC_PATHS = ("/.well-known/",)  # the agent card stays readable without a token


class DelegationMiddleware:
    """Takes the person's token from `Authorization`, verifies it by exchanging
    it, asks the gateway whether this person may use this agent, and serves
    the request on that person's behalf.

    `check_access` (optional) is an async callable returning the gateway's
    HTTP status for the current person, e.g. `Gateway.check_access`; its
    answer is cached with the exchanged token. Without it, a person the
    gateway refuses gets a failed task instead of a 403."""

    def __init__(self, app, delegation: Delegation, check_access=None):
        self.app = app
        self.delegation = delegation
        self.check_access = check_access
        self._allowed: dict[str, float] = {}

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"].startswith(PUBLIC_PATHS):
            return await self.app(scope, receive, send)
        auth = dict(scope.get("headers") or []).get(b"authorization", b"").decode()
        token = auth[7:].strip() if auth[:7].lower() == "bearer " else None
        if token is None:
            if self.delegation.required:
                return await _deny(send, 401, "this agent acts only on behalf of a person: send their access token")
            return await self.app(scope, receive, send)
        try:
            exchanged = await self.delegation.exchange(token)  # the IdP's check; cached for the gateway calls
        except DelegationError as e:
            log.warning("delegation refused: %s", e)  # the reason, never the token
            return await _deny(send, 401, "invalid person token")
        with on_behalf_of(token):
            if self.check_access is not None:
                key = hashlib.sha256(token.encode()).hexdigest()
                if self._allowed.get(key, 0) <= time.time():
                    status = await self.check_access()
                    if status != 200:
                        log.warning("gateway refused the person: HTTP %s", status)
                        return await _deny(send, 403 if status == 403 else 401,
                                           "this person may not use this agent" if status == 403 else "refused by the gateway")
                    now = time.time()
                    self._allowed = {k: v for k, v in self._allowed.items() if v > now}
                    self._allowed[key] = _exp(exchanged)
            return await self.app(scope, receive, send)


async def _deny(send, status: int, message: str) -> None:
    body = json.dumps({"error": message}).encode()
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"application/json"), (b"www-authenticate", b"Bearer")]})
    await send({"type": "http.response.body", "body": body})
