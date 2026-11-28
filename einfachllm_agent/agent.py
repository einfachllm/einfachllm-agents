"""`build_agent`: the one function an agent author calls."""

from __future__ import annotations

import os
from collections.abc import Iterable, Mapping

from google.adk.agents import LlmAgent

from .chain import remote_agents
from .delegation import Delegation, DelegationSettings, default_delegation
from .gateway import Gateway, GatewaySettings
from .tools import GatewayToolset

# Rules every agent on this platform follows. An agent's own instruction says
# what it is for; these say how it behaves.
BASE_RULES = """
Platform rules:
- You act only through your tools. You have no shell, no kubectl, no files.
- Read before you conclude: never invent names, revisions, numbers or values.
- Name the namespace and the object in everything you report.
- A change runs with dry_run=true first; show the result. Run it for real only
  after the user agreed; the platform then asks them to confirm that call.
- If a tool fails or you lack a tool for something, say so plainly.
- Be short and concrete."""


def build_agent(
    *,
    name: str,
    description: str,
    instruction: str,
    mcp_servers: Iterable[str] = (),
    agents: Iterable[str] | Mapping[str, str] = (),
    settings: GatewaySettings | None = None,
    delegation: DelegationSettings | None = None,
) -> LlmAgent:
    """An ADK agent that reaches nothing but einfachllm.

    name         agent name (also the default AGENT_TAG log label)
    description  one line; it becomes the A2A agent card's description
    instruction  what this agent is for and how it works on its task
    mcp_servers  ids of the gateway's MCP servers whose tools it uses
    agents       ids of the gateway's A2A agents it may ask (`/a2a/<id>`), or ids
                 mapped to a description for the model; each
                 offered to the model as a tool; the gateway runs the call as
                 an agent chain for the same person (chain.py)
    delegation   acting on behalf of a person; default from AGENT_DELEGATION
                 and DELEGATION_* (see delegation.py)
    """
    gateway = Gateway(agent_tag=name, settings=settings, delegation=Delegation(delegation) if delegation else default_delegation())
    namespaces = os.environ.get("AGENT_NAMESPACES", "")
    scope = f"\nWork only in these namespaces: {namespaces}." if namespaces else ""
    agent = LlmAgent(
        name=name,
        model=gateway.model(),
        description=description,
        instruction=instruction.strip() + scope + "\n" + BASE_RULES,
        tools=[*([GatewayToolset(gateway, mcp_servers)] if mcp_servers else []), *remote_agents(gateway, agents)],
        before_model_callback=gateway.before_model_callback,
    )
    # serve.py asks the gateway whether a person may use the agent
    object.__setattr__(agent, "_einfachllm_gateway", gateway)
    return agent
