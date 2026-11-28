"""Find an agent's `root_agent` by module name (AGENT_MODULE or an argument)."""

from __future__ import annotations

import importlib
import os

from google.adk.agents import BaseAgent


def load_agent(module: str | None = None) -> BaseAgent:
    module = module or os.environ.get("AGENT_MODULE")
    if not module:
        raise RuntimeError("name the agent module, e.g. AGENT_MODULE=agents.helm_agent")
    mod = importlib.import_module(module)
    agent = getattr(mod, "root_agent", None)
    if agent is None:
        agent = getattr(importlib.import_module(f"{module}.agent"), "root_agent")
    return agent
