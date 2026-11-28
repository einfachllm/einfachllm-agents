"""Agent chains: the handle is kept per request, sent on every gateway call
instead of the person's token, and the remote-agent tools carry it."""

from __future__ import annotations

import asyncio

import httpx
import pytest

from einfachllm_agent import Delegation, DelegationSettings, Gateway, GatewaySettings
from einfachllm_agent.chain import HEADER, ChainMiddleware, current_chain, remote_agents, within_chain
from einfachllm_agent.delegation import on_behalf_of

SETTINGS = GatewaySettings(url="http://gw:8000", model="m", api_key="ein_agent", token_file=None)


class FakeDelegation(Delegation):
    """Delegation that 'exchanges' a person token without an IdP."""

    def __init__(self):
        super().__init__(DelegationSettings(mode="optional", flow="keycloak", token_url="http://idp/token",
                                            client_id="c", client_secret="s", audience="gw"))

    async def exchange(self, subject_token: str) -> str:
        return f"exchanged-{subject_token}"


def test_without_chain_the_person_is_sent():
    gw = Gateway("assistant", SETTINGS, FakeDelegation())
    with on_behalf_of("alice-token"):
        headers = asyncio.run(gw.headers(None))
    assert headers["EinfachLLM-On-Behalf-Of"] == "exchanged-alice-token"
    assert HEADER not in headers


def test_within_a_chain_the_handle_replaces_the_person():
    # The gateway refuses a call with both (403 "cannot be combined").
    gw = Gateway("watcher", SETTINGS, FakeDelegation())
    with on_behalf_of("alice-token"), within_chain("handle-1"):
        headers = asyncio.run(gw.headers(None))
    assert headers[HEADER] == "handle-1"
    assert "EinfachLLM-On-Behalf-Of" not in headers
    assert headers["Authorization"] == "Bearer ein_agent"


def _scope(handle: str | None):
    headers = [(b"content-type", b"application/json")]
    if handle is not None:
        headers.append((HEADER.lower().encode(), handle.encode()))
    return {"type": "http", "path": "/", "headers": headers}


def test_middleware_keeps_the_handle_per_request():
    seen = []

    async def app(scope, receive, send):
        await asyncio.sleep(0.01)  # overlap the requests
        seen.append((dict(scope["headers"]).get(HEADER.lower().encode()), current_chain()))

    mw = ChainMiddleware(app)

    async def main():
        await asyncio.gather(mw(_scope("h-a"), None, None), mw(_scope("h-b"), None, None), mw(_scope(None), None, None))

    asyncio.run(main())
    assert sorted(seen, key=str) == sorted([(b"h-a", "h-a"), (b"h-b", "h-b"), (None, None)], key=str)
    assert current_chain() is None


def test_middleware_ignores_an_empty_handle():
    seen = []

    async def app(scope, receive, send):
        seen.append(current_chain())

    asyncio.run(ChainMiddleware(app)(_scope("  "), None, None))
    assert seen == [None]


def test_remote_agent_tools_send_through_the_gateway_with_the_right_headers():
    gw = Gateway("assistant", SETTINGS, FakeDelegation())
    [tool] = remote_agents(gw, {"deploy-watcher": "Checks deployments."})
    assert tool.name == "deploy_watcher"
    assert tool.description == "Checks deployments."
    remote = tool.agent
    # A built card, not a URL: ADK refuses a fetched card over http off loopback.
    assert remote._agent_card_source is None
    [interface] = remote._agent_card.supported_interfaces
    assert (interface.url, interface.protocol_binding, interface.protocol_version) == (
        "http://gw:8000/a2a/deploy-watcher", "JSONRPC", "1.0")

    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={})

    client = remote._httpx_client
    client._transport = httpx.MockTransport(handler)

    async def call():
        with on_behalf_of("alice-token"):
            await client.get("http://gw:8000/a2a/deploy-watcher/.well-known/agent-card.json")
        with within_chain("handle-7"):
            await client.post("http://gw:8000/a2a/deploy-watcher", json={})

    asyncio.run(call())
    first, second = requests
    assert first.headers["authorization"] == "Bearer ein_agent"
    assert first.headers["einfachllm-on-behalf-of"] == "exchanged-alice-token"
    assert first.headers["a2a-version"] == "1.0"
    assert second.headers[HEADER] == "handle-7"
    assert "einfachllm-on-behalf-of" not in second.headers


def test_agent_ids_without_descriptions_and_no_agents():
    gw = Gateway("assistant", SETTINGS, FakeDelegation())
    assert [t.name for t in remote_agents(gw, ["a-b", "c"])] == ["a_b", "c"]
    assert remote_agents(gw, []) == []


def test_static_card_names_the_public_address(monkeypatch):
    monkeypatch.setenv("EINFACHLLM_API_KEY", "k")
    monkeypatch.setenv("AGENT_MODULE", "agents.ops_assistant")  # serve builds its app on import
    from einfachllm_agent.loader import load_agent
    from einfachllm_agent.serve import ChainMiddleware as Outer, app, agent_card

    assert isinstance(app, Outer), "the chain middleware wraps everything"
    card = agent_card(load_agent("agents.ops_assistant"), "ops-assistant.agents.svc", 8080)
    assert card.name == "ops_assistant"
    assert [(i.url, i.protocol_binding, i.protocol_version) for i in card.supported_interfaces] == [
        ("http://ops-assistant.agents.svc:8080", "JSONRPC", "1.0")
    ]
    assert card.capabilities.streaming is True
