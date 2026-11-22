"""`build_agent`: the one function an agent author calls."""

from __future__ import annotations

import os
from collections.abc import Iterable

from google.adk.agents import LlmAgent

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
    mcp_servers: Iterable[str],
    settings: GatewaySettings | None = None,
) -> LlmAgent:
    """An ADK agent that reaches nothing but einfachllm.

    name         agent name (also the default AGENT_TAG log label)
    description  one line; it becomes the A2A agent card's description
    instruction  what this agent is for and how it works on its task
    mcp_servers  ids of the gateway's MCP servers whose tools it uses
    """
    gateway = Gateway(agent_tag=name, settings=settings)
    namespaces = os.environ.get("AGENT_NAMESPACES", "")
    scope = f"\nWork only in these namespaces: {namespaces}." if namespaces else ""
    return LlmAgent(
        name=name,
        model=gateway.model(),
        description=description,
        instruction=instruction.strip() + scope + "\n" + BASE_RULES,
        tools=[GatewayToolset(gateway, mcp_servers)],
        before_model_callback=gateway.before_model_callback,
    )
