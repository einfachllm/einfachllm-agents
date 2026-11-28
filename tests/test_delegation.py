"""Delegation (acting on behalf of a person) against a fake identity provider."""

import asyncio
import base64
import json
import time
import urllib.parse

import httpx
import pytest

from einfachllm_agent import Delegation, DelegationError, DelegationSettings, Gateway, GatewaySettings, on_behalf_of
from einfachllm_agent.delegation import DelegationMiddleware, current_subject


def _jwt(exp: float) -> str:
    def b64(obj):
        return base64.urlsafe_b64encode(json.dumps(obj).encode()).rstrip(b"=").decode()
    return f"{b64({'alg': 'none'})}.{b64({'exp': exp})}.sig"


class FakeIdP:
    """Answers token requests; `good` subject tokens exchange, others are refused."""

    def __init__(self, good=("person-token",), lifetime=900):
        self.good, self.lifetime, self.forms = set(good), lifetime, []

    def handler(self, request: httpx.Request) -> httpx.Response:
        form = dict(urllib.parse.parse_qsl(request.content.decode()))
        self.forms.append(form)
        subject = form.get("subject_token") or form.get("assertion")
        if subject not in self.good:
            return httpx.Response(400, json={"error": "invalid_request", "error_description": "Invalid token"})
        return httpx.Response(200, json={"access_token": _jwt(time.time() + self.lifetime)})

    def delegation(self, **overrides) -> Delegation:
        settings = dict(mode="required", flow="keycloak", token_url="http://idp/token", client_id="helm-agent",
                        client_secret="s3cret", audience="einfachllm-gateway", scope="gateway-audience")
        settings.update(overrides)
        return Delegation(DelegationSettings(**settings), client=httpx.AsyncClient(transport=httpx.MockTransport(self.handler)))


def test_keycloak_exchange_form_and_cache():
    idp = FakeIdP()
    d = idp.delegation()
    first = asyncio.run(d.exchange("person-token"))
    assert asyncio.run(d.exchange("person-token")) == first      # cached, no second request
    assert len(idp.forms) == 1
    form = idp.forms[0]
    assert form["grant_type"] == "urn:ietf:params:oauth:grant-type:token-exchange"
    assert form["subject_token"] == "person-token"
    assert form["audience"] == "einfachllm-gateway" and form["scope"] == "gateway-audience"
    assert form["client_id"] == "helm-agent" and form["client_secret"] == "s3cret"


def test_entra_on_behalf_of_form():
    idp = FakeIdP()
    d = idp.delegation(flow="entra", audience="", scope="api://gw/access_as_user")
    asyncio.run(d.exchange("person-token"))
    form = idp.forms[0]
    assert form["grant_type"] == "urn:ietf:params:oauth:grant-type:jwt-bearer"
    assert form["requested_token_use"] == "on_behalf_of"
    assert form["assertion"] == "person-token" and form["scope"] == "api://gw/access_as_user"


def test_token_near_expiry_is_exchanged_again():
    idp = FakeIdP(lifetime=30)  # inside the renewal margin
    d = idp.delegation()
    asyncio.run(d.exchange("person-token"))
    asyncio.run(d.exchange("person-token"))
    assert len(idp.forms) == 2


def test_refused_token_raises():
    with pytest.raises(DelegationError, match="Invalid token"):
        asyncio.run(FakeIdP().delegation().exchange("forged"))


def test_header_required_optional_off():
    idp = FakeIdP()
    required, optional = idp.delegation(), idp.delegation(mode="optional")
    with pytest.raises(DelegationError):                 # required, no person: fail closed
        asyncio.run(required.header())
    assert asyncio.run(optional.header()) == {}          # optional, no person: own rights
    assert asyncio.run(Delegation(DelegationSettings(mode="off")).header()) == {}
    with on_behalf_of("person-token"):
        header = asyncio.run(required.header())
    assert list(header) == ["EinfachLLM-On-Behalf-Of"] and header["EinfachLLM-On-Behalf-Of"].count(".") == 2


def test_gateway_headers_carry_both_credentials():
    gw = Gateway("helm_agent", GatewaySettings(url="u", model="m", api_key="ein_key", token_file=None),
                 delegation=FakeIdP().delegation())
    with on_behalf_of("person-token"):
        headers = asyncio.run(gw.headers(None))
    assert headers["Authorization"] == "Bearer ein_key"
    assert "EinfachLLM-On-Behalf-Of" in headers


def test_settings_refuse_incomplete_config():
    with pytest.raises(ValueError, match="DELEGATION_TOKEN_URL"):
        DelegationSettings(mode="required", flow="keycloak", token_url="", client_id="a", client_secret="b", audience="c")
    with pytest.raises(ValueError, match="AGENT_DELEGATION"):
        DelegationSettings(mode="sometimes")


def _call(middleware, path="/", auth=None, check_access=None):
    """Drive the ASGI middleware; return (status, subject seen by the inner app)."""
    seen = {}

    async def inner(scope, receive, send):
        seen["subject"] = current_subject()
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"{}"})

    sent = []

    async def send(message):
        sent.append(message)

    async def receive():
        return {"type": "http.request", "body": b""}

    headers = [(b"authorization", auth.encode())] if auth else []
    mw = middleware if isinstance(middleware, DelegationMiddleware) else DelegationMiddleware(inner, middleware, check_access)
    mw.app = inner
    asyncio.run(mw({"type": "http", "path": path, "headers": headers}, receive, send))
    return sent[0]["status"], seen.get("subject", "not called")


def test_middleware_required():
    d = FakeIdP().delegation()
    assert _call(d) == (401, "not called")                                       # no person
    assert _call(d, auth="Bearer forged") == (401, "not called")                 # refused by the IdP
    assert _call(d, auth="Bearer person-token") == (200, "person-token")         # served for the person
    assert _call(d, path="/.well-known/agent-card.json") == (200, None)          # the card stays public


def test_middleware_optional_serves_without_person():
    assert _call(FakeIdP().delegation(mode="optional")) == (200, None)


def test_middleware_asks_the_gateway_once_per_person_token():
    calls = []

    async def gateway_says(status):
        calls.append(status)
        return status

    async def allowed():
        return await gateway_says(200)

    async def refused():
        return await gateway_says(403)

    d = FakeIdP().delegation()
    mw = DelegationMiddleware(None, d, check_access=allowed)
    assert _call(mw, auth="Bearer person-token") == (200, "person-token")
    assert _call(mw, auth="Bearer person-token") == (200, "person-token")
    assert calls == [200]                                                        # cached until the token expires
    assert _call(d, auth="Bearer person-token", check_access=refused) == (403, "not called")
