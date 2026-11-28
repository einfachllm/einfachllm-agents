"""Agent chains (einfachllm docs/agent-chains.md): one agent calling another
through the gateway, for the same person.

When agent A sends to agent B through the gateway's `/a2a/<b>`, the gateway
writes a chain node (who called, for whom) and forwards the send with a handle
in `EinfachLLM-Chain`. B carries that handle, unchanged, on every call it makes
to the gateway while working on that request: model calls, tool calls and its
own sends to further agents. The gateway then attributes those calls to the
run, and for a chain-only agent narrows them to what every agent before it and
the person at the start may do.

This module keeps the handle per request (a context variable the A2A
middleware sets, like the person in delegation.py) and makes the agents another
agent may call available as tools (`remote_agents`).

Rules the gateway enforces, which the headers here follow:
- a call carries either a chain handle or a person's delegation token, never
  both (the handle already names its person);
- a chain-only agent's calls without a handle are refused.
"""

from __future__ import annotations

import contextvars
import re
from collections.abc import Iterable, Mapping
from contextlib import contextmanager

import httpx

HEADER = "EinfachLLM-Chain"

_handle: contextvars.ContextVar[str | None] = contextvars.ContextVar("einfachllm_chain_handle", default=None)


def current_chain() -> str | None:
    return _handle.get()


@contextmanager
def within_chain(handle: str | None):
    """Serve everything inside this block as part of the chain with this handle."""
    reset = _handle.set(handle)
    try:
        yield
    finally:
        _handle.reset(reset)


class ChainMiddleware:
    """Takes the gateway's chain handle from the incoming A2A request and keeps
    it for everything the request runs. The handle is no credential: it works
    only together with this agent's own key, so it is not checked here."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        handle = dict(scope.get("headers") or []).get(HEADER.lower().encode(), b"").decode().strip()
        with within_chain(handle or None):
            return await self.app(scope, receive, send)


_TOOL_NAME = re.compile(r"[^a-zA-Z0-9_]")


def remote_agents(gateway, agents: Iterable[str] | Mapping[str, str]) -> list:
    """One tool per agent this agent may call through the gateway's `/a2a`:
    ids, or ids mapped to what the model should know about each (otherwise
    the description comes from the agent's card on the first call).

    Each is an ADK RemoteA2aAgent wrapped as an AgentTool: the calling agent
    keeps the conversation and gets the other agent's answer back. Every HTTP
    request carries this agent's credential and, through
    `gateway.headers`, the person it serves or the chain it is part of.

    The called agent must answer without asking a person to confirm anything
    (a task in INPUT_REQUIRED cannot be relayed here); use read-only agents.
    """
    from a2a.types import AgentCapabilities, AgentCard, AgentInterface
    from google.adk.agents.remote_a2a_agent import RemoteA2aAgent
    from google.adk.tools.agent_tool import AgentTool

    try:  # A2A 1.x: servers treat a request without it as 0.3
        from a2a.utils.constants import PROTOCOL_VERSION_CURRENT, VERSION_HEADER
        version_headers = {VERSION_HEADER: PROTOCOL_VERSION_CURRENT}
    except ImportError:
        version_headers = {}

    async def add_headers(request: httpx.Request) -> None:
        # Read per request: the workload token rotates, and the person or the
        # chain is the one of the request being served right now.
        request.headers.update(await gateway.headers(None))

    descriptions = dict(agents) if isinstance(agents, Mapping) else {a: "" for a in agents}
    tools = []
    for agent_id, description in descriptions.items():
        client = httpx.AsyncClient(
            timeout=httpx.Timeout(300.0, connect=10.0),
            headers=version_headers,
            event_hooks={"request": [add_headers]},
        )
        # The card the gateway would serve for /a2a/<id>, built here instead
        # of fetched: one request less per call, and ADK refuses a fetched card
        # (and its RPC URL) over plain http on anything but loopback, while an
        # in-cluster gateway is often plain http. Transport security is the
        # gateway URL's: the model and tool calls go there the same way.
        card = AgentCard(
            name=agent_id,
            description=description,
            version="0.1.0",
            supported_interfaces=[AgentInterface(url=f"{gateway.settings.url}/a2a/{agent_id}",
                                                 protocol_binding="JSONRPC", protocol_version="1.0")],
            capabilities=AgentCapabilities(streaming=True),
            default_input_modes=["text/plain"],
            default_output_modes=["text/plain"],
        )
        remote = RemoteA2aAgent(
            name=_TOOL_NAME.sub("_", agent_id),
            agent_card=card,
            description=description,
            httpx_client=client,
        )
        tools.append(AgentTool(agent=remote))
    return tools
