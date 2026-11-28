"""Serve the agent named by AGENT_MODULE over A2A.

    AGENT_MODULE=agents.helm_agent uvicorn einfachllm_agent.serve:app --port 8080

A2A_PUBLIC_HOST / A2A_PUBLIC_PORT are what the card advertises.

Two ways callers reach it:
- **Through the gateway** (`upstreams.a2a`): the gateway authenticates the
  caller, checks its A2A allowlist and binds the task to its team. The agent
  then acts with its own rights; the gateway does not pass a person's token on.
- **From an app, for a person** (AGENT_DELEGATION optional/required): the app
  sends the person's access token as `Authorization: Bearer`. The middleware
  below exchanges it at the IdP before the request runs (an invalid token is a
  401 here) and every gateway call of that request carries the person.

The endpoint has no other auth: let only the gateway and the apps that send
person tokens reach it (NetworkPolicy), and with `required` nothing runs
without a person.
"""

from __future__ import annotations

import os

from a2a.types import AgentCapabilities, AgentCard, AgentInterface, AgentSkill
from google.adk.a2a.utils.agent_to_a2a import to_a2a

from .chain import ChainMiddleware
from .delegation import DelegationMiddleware, default_delegation
from .loader import load_agent


def agent_card(agent, host: str, port: int) -> AgentCard:
    """A static card. Without one, `to_a2a` lists the agent's MCP tools at
    startup, outside any request: a chain-only agent or one that acts only for
    a person is refused there, and the start logs an error for nothing."""
    return AgentCard(
        name=agent.name,
        description=agent.description,
        version="0.1.0",
        supported_interfaces=[AgentInterface(url=f"http://{host}:{port}", protocol_binding="JSONRPC", protocol_version="1.0")],
        capabilities=AgentCapabilities(streaming=True),
        default_input_modes=["text/plain"],
        default_output_modes=["text/plain"],
        skills=[AgentSkill(id=agent.name, name=agent.name, description=agent.description, tags=["llm"])],
    )


def build_app():
    agent = load_agent()
    gateway = getattr(agent, "_einfachllm_gateway", None)
    host = os.environ.get("A2A_PUBLIC_HOST", "localhost")
    port = int(os.environ.get("A2A_PUBLIC_PORT", "8080"))
    app = to_a2a(agent, host=host, port=port, agent_card=agent_card(agent, host, port))
    delegation = default_delegation()
    if delegation.enabled:
        app = DelegationMiddleware(app, delegation, check_access=gateway.check_access if gateway else None)
    # Outermost: a send that came through the gateway from another agent
    # carries the chain handle, kept for everything this request runs.
    return ChainMiddleware(app)


app = build_app()
