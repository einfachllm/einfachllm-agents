"""A small template for ADK agents that run behind einfachllm.

An agent is a module with `root_agent = build_agent(...)`; everything about
the gateway (credential, model, tools, run correlation, confirmations, A2A
serving) lives here, so every agent behaves the same way.
"""

from .agent import BASE_RULES, build_agent
from .delegation import Delegation, DelegationError, DelegationSettings, on_behalf_of
from .gateway import Gateway, GatewaySettings
from .tools import GatewayToolset, needs_confirmation

__all__ = [
    "BASE_RULES", "Delegation", "DelegationError", "DelegationSettings", "Gateway", "GatewaySettings",
    "GatewayToolset", "build_agent", "needs_confirmation", "on_behalf_of",
]
